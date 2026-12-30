"""``headerless_duration`` against MPEG streams built byte by byte (issue #312).

No ffmpeg, no files. Frame lengths and samples per frame are written out from the MPEG audio
tables, not computed by the parser's own formula, so a wrong table or formula shows up as a
wrong duration. Tag bodies hold valid frames of the stream they are attached to: a tag that
is not skipped adds time.

The bounded-work tests for near-miss headers are in ``test_clip_probe_vbr.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import pytest

from backend.services.mpeg_frames import headerless_duration

MPEG1, MPEG2, MPEG25, RESERVED_VERSION = 0b11, 0b10, 0b00, 0b01
LAYER1, LAYER2, LAYER3, RESERVED_LAYER = 0b11, 0b10, 0b01, 0b00
STEREO, MONO = 0b00, 0b11


@dataclass(frozen=True)
class Kind:
    """One kind of frame: its header fields, and what the MPEG tables say it holds."""

    version: int
    layer: int
    bitrate_index: int
    rate_index: int
    length: int
    samples: int
    sample_rate: int
    padding: int = 0
    mode: int = STEREO

    def frame(self) -> bytes:
        header = (
            0x7FF << 21
            | self.version << 19
            | self.layer << 17
            | 1 << 16  # no CRC
            | self.bitrate_index << 12
            | self.rate_index << 10
            | self.padding << 9
            | self.mode << 6
        )
        return header.to_bytes(4, "big") + bytes(self.length - 4)

    def seconds(self, frames: int) -> float:
        return frames * self.samples / self.sample_rate


# MPEG 1 Layer III, 128 kbit/s, 44.1 kHz.
MP3 = Kind(MPEG1, LAYER3, 9, 0, length=417, samples=1152, sample_rate=44100)
# MPEG 2 Layer III, 8 kbit/s, 24 kHz: 24-byte frames, small enough to hide in any tag.
TINY = Kind(MPEG2, LAYER3, 1, 1, length=24, samples=576, sample_rate=24000)


# ---- versions and layers --------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param(Kind(MPEG1, LAYER1, 4, 0, 136, 384, 44100), id="mpeg1-layer1-128k"),
        pytest.param(Kind(MPEG1, LAYER2, 8, 1, 384, 1152, 48000), id="mpeg1-layer2-128k"),
        pytest.param(MP3, id="mpeg1-layer3-128k"),
        pytest.param(Kind(MPEG2, LAYER1, 8, 1, 256, 384, 24000), id="mpeg2-layer1-128k"),
        pytest.param(Kind(MPEG2, LAYER2, 8, 0, 417, 1152, 22050), id="mpeg2-layer2-64k"),
        pytest.param(Kind(MPEG2, LAYER3, 8, 0, 208, 576, 22050), id="mpeg2-layer3-64k"),
        pytest.param(Kind(MPEG25, LAYER1, 1, 0, 136, 384, 11025), id="mpeg2.5-layer1-32k"),
        pytest.param(Kind(MPEG25, LAYER2, 4, 1, 384, 1152, 12000), id="mpeg2.5-layer2-32k"),
        pytest.param(Kind(MPEG25, LAYER3, 2, 2, 144, 576, 8000), id="mpeg2.5-layer3-16k"),
        # A padded frame is one slot longer: 4 bytes in Layer I, 1 byte in II and III.
        pytest.param(Kind(MPEG1, LAYER1, 4, 0, 140, 384, 44100, padding=1), id="padded-layer1"),
        pytest.param(Kind(MPEG1, LAYER3, 9, 0, 418, 1152, 44100, padding=1), id="padded-layer3"),
    ],
)
def test_a_stream_lasts_its_frames_samples(kind: Kind) -> None:
    assert headerless_duration(kind.frame() * 10) == pytest.approx(kind.seconds(10))


def test_a_variable_bitrate_stream_counts_every_frame() -> None:
    # 64 kbit/s (208 bytes) and 128 kbit/s (417 bytes) frames of one MPEG 1 Layer III stream.
    quiet = replace(MP3, bitrate_index=5, length=208)
    data = MP3.frame() + quiet.frame() * 6 + MP3.frame() * 3
    assert headerless_duration(data) == pytest.approx(MP3.seconds(10))


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param(replace(MP3, version=RESERVED_VERSION), id="reserved-version"),
        pytest.param(replace(MP3, layer=RESERVED_LAYER), id="reserved-layer"),
        pytest.param(replace(MP3, bitrate_index=0), id="free-format"),
        pytest.param(replace(MP3, bitrate_index=15), id="bad-bitrate"),
        pytest.param(replace(MP3, rate_index=3), id="reserved-sample-rate"),
    ],
)
def test_a_stream_of_unsupported_headers_has_no_length(kind: Kind) -> None:
    assert headerless_duration(kind.frame() * 10) is None


@pytest.mark.parametrize(
    "data", [b"", b"\xff\xfb", bytes(4096)], ids=["empty", "half-a-header", "silence"]
)
def test_data_without_a_frame_has_no_length(data: bytes) -> None:
    assert headerless_duration(data) is None


# ---- finding the first frame, resyncing, and the end ------------------------------------------


def test_a_lone_header_before_the_stream_is_not_its_first_frame() -> None:
    # A valid header, but what follows its frame is not one.
    lone = MP3.frame()[:4] + bytes(50)
    assert headerless_duration(lone + TINY.frame() * 20) == pytest.approx(TINY.seconds(20))


def test_a_frame_that_ends_with_the_audio_needs_no_frame_after_it() -> None:
    assert headerless_duration(MP3.frame()) == pytest.approx(MP3.seconds(1))


def test_a_frame_followed_by_another_kind_of_frame_does_not_start_the_stream() -> None:
    data = MP3.frame() + TINY.frame() * 20
    assert headerless_duration(data) == pytest.approx(TINY.seconds(20))


@pytest.mark.parametrize(
    "between",
    [
        pytest.param(b"\x55" * 50, id="garbage"),
        pytest.param(MP3.frame()[:4] + b"\x55" * 50, id="a-near-miss-header"),
        pytest.param(TINY.frame() * 5, id="frames-of-another-stream"),
    ],
)
def test_the_count_resumes_after_an_interruption(between: bytes) -> None:
    data = MP3.frame() * 4 + between + MP3.frame() * 3
    assert headerless_duration(data) == pytest.approx(MP3.seconds(7))


def test_the_count_stops_where_no_frame_follows_within_the_resync_window() -> None:
    # The window is 8 KiB; twice that is a gap no resync may cross.
    data = MP3.frame() * 4 + bytes(16 * 1024) + MP3.frame() * 3
    assert headerless_duration(data) == pytest.approx(MP3.seconds(4))


@pytest.mark.parametrize("kept", [2, 4, 416], ids=["mid-header", "header-only", "last-byte-gone"])
def test_a_final_frame_cut_short_is_not_counted(kept: int) -> None:
    data = MP3.frame() * 5 + MP3.frame()[:kept]
    assert headerless_duration(data) == pytest.approx(MP3.seconds(5))


# ---- tags -------------------------------------------------------------------------------------


def id3v2(body: bytes, *, footer: bool = False) -> bytes:
    """An ID3v2.4 tag; its size field is syncsafe and leaves out the header and the footer."""
    size = bytes((len(body) >> shift) & 0x7F for shift in (21, 14, 7, 0))
    rest = b"\x04\x00" + (b"\x10" if footer else b"\x00") + size
    return b"ID3" + rest + body + (b"3DI" + rest if footer else b"")


def id3v1(body: bytes) -> bytes:
    return b"TAG" + body.ljust(125, b"\x00")


def ape(items: bytes, *, header: bool) -> bytes:
    """An APEv2 tag; its size field covers the items and the footer, never the header."""

    def block(flags: int) -> bytes:
        numbers = (2000, len(items) + 32, 1, flags)
        return b"APETAGEX" + b"".join(n.to_bytes(4, "little") for n in numbers) + bytes(8)

    has_header, is_header = 0x80000000, 0x20000000
    if header:
        return block(has_header | is_header) + items + block(has_header)
    return items + block(0)


DECOY = TINY.frame() * 5
AUDIO = TINY.frame() * 40


@pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param(id3v2(DECOY), b"", id="id3v2"),
        pytest.param(id3v2(TINY.frame() * 200), b"", id="id3v2-with-a-multi-byte-size"),
        pytest.param(id3v2(DECOY) + id3v2(DECOY), b"", id="two-id3v2-tags"),
        # Only a parser that steps over the footer finds the second tag's header.
        pytest.param(id3v2(DECOY, footer=True) + id3v2(DECOY), b"", id="id3v2-footer"),
        pytest.param(b"", id3v1(DECOY), id="id3v1"),
        pytest.param(b"", ape(DECOY, header=True), id="ape-with-header"),
        pytest.param(b"", ape(DECOY, header=False), id="ape-footer-only"),
        pytest.param(b"", ape(DECOY, header=True) + id3v1(DECOY), id="ape-then-id3v1"),
        pytest.param(
            id3v2(DECOY), ape(DECOY, header=False) + id3v1(DECOY), id="id3v2-ape-and-id3v1"
        ),
    ],
)
def test_frames_inside_tags_are_not_audio(before: bytes, after: bytes) -> None:
    assert headerless_duration(before + AUDIO + after) == pytest.approx(TINY.seconds(40))


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(id3v2(DECOY), id="id3v2"),
        pytest.param(id3v2(DECOY) + id3v1(DECOY), id="id3v2-and-id3v1"),
        pytest.param(ape(DECOY, header=True), id="ape"),
        pytest.param(id3v2(DECOY)[:60], id="id3v2-longer-than-the-file"),
        pytest.param(b"ID3\x04\x00", id="id3v2-header-cut-short"),
    ],
)
def test_a_file_of_only_tags_has_no_length(data: bytes) -> None:
    assert headerless_duration(data) is None


# ---- length headers ---------------------------------------------------------------------------

MP3_MONO = replace(MP3, mode=MONO)
LSF = Kind(MPEG2, LAYER3, 8, 0, length=208, samples=576, sample_rate=22050)
LSF_MONO = replace(LSF, mode=MONO)
FRAMES_FLAG, BYTES_FLAG = 0x1, 0x2


def stream_with(kind: Kind, at: int, marker: bytes) -> bytes:
    """Ten frames of ``kind``, the first with ``marker`` written ``at`` bytes into it."""
    first = kind.frame()
    return first[:at] + marker + first[at + len(marker) :] + kind.frame() * 9


# A Xing or Info header follows the 4-byte frame header and the side information, whose size
# is 32 bytes (MPEG 1 stereo), 17 (MPEG 1 mono, MPEG 2 stereo) or 9 (MPEG 2 mono).
XING_OFFSETS = [
    pytest.param(MP3, 36, id="mpeg1-stereo"),
    pytest.param(MP3_MONO, 21, id="mpeg1-mono"),
    pytest.param(LSF, 21, id="mpeg2-stereo"),
    pytest.param(LSF_MONO, 13, id="mpeg2-mono"),
]


@pytest.mark.parametrize("name", [b"Xing", b"Info"])
@pytest.mark.parametrize(("kind", "offset"), XING_OFFSETS)
def test_a_xing_or_info_frame_count_leaves_the_length_to_the_tag_reader(
    kind: Kind, offset: int, name: bytes
) -> None:
    marker = name + (FRAMES_FLAG | BYTES_FLAG).to_bytes(4, "big")
    assert headerless_duration(stream_with(kind, offset, marker)) is None


@pytest.mark.parametrize(("kind", "offset"), XING_OFFSETS)
def test_a_xing_header_without_a_frame_count_is_measured_by_its_frames(
    kind: Kind, offset: int
) -> None:
    marker = b"Xing" + BYTES_FLAG.to_bytes(4, "big")
    assert headerless_duration(stream_with(kind, offset, marker)) == pytest.approx(kind.seconds(10))


@pytest.mark.parametrize("kind", [MP3, MP3_MONO, LSF, LSF_MONO])
def test_a_vbri_header_leaves_the_length_to_the_tag_reader(kind: Kind) -> None:
    # Fraunhofer's header sits at one fixed place, whatever the version and channel mode.
    assert headerless_duration(stream_with(kind, 36, b"VBRI")) is None


def test_a_length_header_counts_only_in_layer_iii() -> None:
    layer2 = Kind(MPEG1, LAYER2, 8, 1, length=384, samples=1152, sample_rate=48000)
    marker = b"Xing" + FRAMES_FLAG.to_bytes(4, "big")
    assert headerless_duration(stream_with(layer2, 36, marker)) == pytest.approx(layer2.seconds(10))


def test_a_length_header_at_another_channel_modes_offset_is_ignored() -> None:
    marker = b"Xing" + FRAMES_FLAG.to_bytes(4, "big")
    assert headerless_duration(stream_with(MP3, 21, marker)) == pytest.approx(MP3.seconds(10))
