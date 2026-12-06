"""EXPERIMENTAL DJ desk: the personality files, read, made, changed and put in the trash."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from backend.domain.dj import (
    InvalidPersonalityError,
    PersonalityExistsError,
    PersonalityNotFoundError,
)
from backend.services.streaming.dj_personalities import PersonalityStore, StationProfiles

NOW = datetime(2026, 12, 6, 14, 30, 5, tzinfo=UTC)
LIFE = (
    "Born: 1975-05-01\n\n"
    "- 2001-07-29 to 2014-12-31 [Dutch]: A friend.\n"
    "- 2002-09-14 big: Met Kris.\n"
)
ADA = {
    "name": "Ada Vance",
    "worldview": "Most days are ordinary.",
    "values": ["Loyalty"],
    "loves": ["Heavy music"],
    "cannot_stand": "Polish",
    "details": ["Packers"],
    "tics": ["man"],
    "future_field": {"kept": True},
}


def check_life(text: str) -> None:
    if "Born: " not in text:
        raise ValueError("no 'Born: YYYY-MM-DD' line")


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    personas = tmp_path / "personas"
    personas.mkdir()
    (personas / "ada_vance.json").write_text(json.dumps(ADA), "utf-8")
    (personas / "ada_vance_life.md").write_text(LIFE, "utf-8")
    (personas / "README.md").write_text("# not a personality", "utf-8")
    return personas


@pytest.fixture
def store(folder: Path) -> PersonalityStore:
    return PersonalityStore(folder, check_life, lambda: NOW)


def on_disk(folder: Path, slug: str) -> dict[str, object]:
    return json.loads((folder / f"{slug}.json").read_text("utf-8"))  # type: ignore[no-any-return]


def test_the_personalities_are_the_json_files_and_nothing_else(store: PersonalityStore) -> None:
    assert store.slugs() == ["ada_vance"]


def test_a_personality_reads_back_with_its_fields(store: PersonalityStore) -> None:
    ada = store.read("ada_vance")
    assert (ada.slug, ada.name, ada.values, ada.cannot_stand) == (
        "ada_vance",
        "Ada Vance",
        ("Loyalty",),
        "Polish",
    )
    assert ada.never_says == ()  # a field the file does not have is empty


@pytest.mark.parametrize("slug", ["nobody", "../ada_vance", "Ada_Vance", "ada vance", "", "a/b"])
def test_a_slug_that_is_not_a_personality_is_not_found(store: PersonalityStore, slug: str) -> None:
    with pytest.raises(PersonalityNotFoundError):
        store.read(slug)


def test_a_new_personality_gets_a_slug_from_its_name(store: PersonalityStore, folder: Path) -> None:
    made = store.create("Dana  O'Reilly!", copy_from=None)
    assert made.slug == "dana_o_reilly"
    assert made.name == "Dana O'Reilly!"  # spaces run together are one
    assert on_disk(folder, "dana_o_reilly")["name"] == made.name
    assert store.slugs() == ["ada_vance", "dana_o_reilly"]


def test_a_name_already_taken_is_refused_and_a_blank_one_too(store: PersonalityStore) -> None:
    with pytest.raises(PersonalityExistsError):
        store.create("ada vance", copy_from=None)
    with pytest.raises(InvalidPersonalityError) as blank:
        store.create("  !! ", copy_from=None)
    assert blank.value.field == "name"


def test_a_copy_takes_the_fields_and_the_life_of_the_original(
    store: PersonalityStore, folder: Path
) -> None:
    made = store.create("Ada Two", copy_from="ada_vance")
    assert (made.worldview, made.values, made.name) == (
        "Most days are ordinary.",
        ("Loyalty",),
        "Ada Two",
    )
    assert store.read_life("ada_two") == LIFE
    assert on_disk(folder, "ada_two")["future_field"] == {"kept": True}


def test_copying_a_personality_that_is_not_there_is_not_found(store: PersonalityStore) -> None:
    with pytest.raises(PersonalityNotFoundError):
        store.create("Ghost", copy_from="ghost")


def test_saving_changes_the_fields_given_and_keeps_the_rest_of_the_file(
    store: PersonalityStore, folder: Path
) -> None:
    saved = store.save(
        "ada_vance", {"worldview": "  New idea.  ", "tics": ["man", " ", "dude", "man"]}
    )
    assert (saved.worldview, saved.tics) == ("New idea.", ("man", "dude"))
    written = on_disk(folder, "ada_vance")
    assert written["future_field"] == {"kept": True}
    assert written["values"] == ["Loyalty"]


def test_a_list_is_trimmed_of_blanks_and_repeats_and_keeps_its_order(
    store: PersonalityStore,
) -> None:
    saved = store.save("ada_vance", {"never_says": ["epic", "", "  awesome ", "epic"]})
    assert saved.never_says == ("epic", "awesome")


@pytest.mark.parametrize(
    ("fields", "field"),
    [
        ({"name": "   "}, "name"),
        ({"name": "x" * 61}, "name"),
        ({"worldview": "x" * 2001}, "worldview"),
        ({"tics": ["x" * 301]}, "tics"),
        ({"tics": [str(n) for n in range(61)]}, "tics"),
        ({"tics": "man"}, "tics"),
        ({"nonsense": "x"}, "nonsense"),
    ],
)
def test_a_value_the_desk_will_not_store_names_its_field(
    store: PersonalityStore, folder: Path, fields: dict[str, object], field: str
) -> None:
    before = on_disk(folder, "ada_vance")
    with pytest.raises(InvalidPersonalityError) as refused:
        store.save("ada_vance", fields)
    assert refused.value.field == field
    assert on_disk(folder, "ada_vance") == before


def test_a_life_that_reads_is_saved_and_one_that_does_not_is_refused(
    store: PersonalityStore, folder: Path
) -> None:
    store.save_life("ada_vance", "Born: 1980-01-02\n")
    assert store.read_life("ada_vance") == "Born: 1980-01-02\n"
    with pytest.raises(InvalidPersonalityError) as bad:
        store.save_life("ada_vance", "- 2001-01-01: no birthday\n")
    assert bad.value.field == "life"
    assert "Born" in str(bad.value)
    assert store.read_life("ada_vance") == "Born: 1980-01-02\n"  # the refused text was not kept


def test_an_empty_life_takes_the_life_file_away(store: PersonalityStore, folder: Path) -> None:
    store.save_life("ada_vance", "  \n")
    assert store.read_life("ada_vance") == ""
    assert not (folder / "ada_vance_life.md").exists()


def test_a_life_too_long_is_refused(store: PersonalityStore) -> None:
    with pytest.raises(InvalidPersonalityError):
        store.save_life("ada_vance", "Born: 1980-01-02\n" + "- 2001-01-01: x\n" * 20_000)


def test_a_personality_for_the_trash_goes_there_with_its_life_and_can_be_found_again(
    store: PersonalityStore, folder: Path
) -> None:
    store.trash("ada_vance")
    assert store.slugs() == []
    trash = sorted(path.name for path in (folder / "_trash").iterdir())
    assert trash == ["ada_vance-20261206-143005.json", "ada_vance-20261206-143005_life.md"]
    with pytest.raises(PersonalityNotFoundError):
        store.read("ada_vance")


def test_the_name_of_a_trashed_personality_can_be_used_again(store: PersonalityStore) -> None:
    store.trash("ada_vance")
    assert store.create("Ada Vance", copy_from=None).slug == "ada_vance"


def test_summaries_say_what_a_list_needs(store: PersonalityStore) -> None:
    [ada] = store.summaries(on_air="ada_vance")
    assert (ada.name, ada.loves, ada.cannot_stand, ada.on_air) == (
        "Ada Vance",
        ("Heavy music",),
        "Polish",
        True,
    )
    assert (ada.has_life, ada.life_entries) == (True, 2)
    assert store.summaries(on_air=None)[0].on_air is False


STATION = UUID("f9b9082a-7d76-4589-a396-3cdebfc99a63")
PROFILE = (
    '{\n  "call_letters": "WZOR",\n  "station_id": "f9b9082a-7d76-4589-a396-3cdebfc99a63",\n'
    '  "name": "Razor",\n  "persona": "ada_vance",\n'
    '  "nearby_towns": [\n    "De Pere", "Appleton"\n  ]\n}\n'
)


@pytest.fixture
def profiles(tmp_path: Path) -> StationProfiles:
    (tmp_path / "station_WZOR.json").write_text(PROFILE, "utf-8")
    (tmp_path / "station_broken.json").write_text("{not json", "utf-8")
    (tmp_path / "notes.json").write_text("{}", "utf-8")
    return StationProfiles(tmp_path)


def test_a_station_finds_its_profile_by_id(profiles: StationProfiles) -> None:
    assert profiles.persona_of(STATION) == "ada_vance"
    assert profiles.persona_of(UUID(int=1)) is None


def test_putting_a_personality_on_air_changes_only_that_word(
    profiles: StationProfiles, tmp_path: Path
) -> None:
    profiles.put_on_air(STATION, "dana_o_reilly")
    assert (tmp_path / "station_WZOR.json").read_text("utf-8") == PROFILE.replace(
        '"ada_vance"', '"dana_o_reilly"'
    )
    assert profiles.persona_of(STATION) == "dana_o_reilly"


def test_putting_on_air_at_a_station_with_no_profile_is_not_found(
    profiles: StationProfiles,
) -> None:
    with pytest.raises(PersonalityNotFoundError):
        profiles.put_on_air(UUID(int=1), "ada_vance")


def test_the_personalities_on_air_anywhere(profiles: StationProfiles) -> None:
    assert profiles.on_air_anywhere() == {"ada_vance"}
