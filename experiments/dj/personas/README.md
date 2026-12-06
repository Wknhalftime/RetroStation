# DJ personas

One file per DJ; a station profile names it in `persona`. The whole file goes to the writer with
every request. A DJ may also have a [life by date](#life-by-date).

Keep it short: only what can change how a break sounds. A writer tends to use what it is given,
so spare detail turns up on air. For the same reason, name no detail outside `loves`,
`cannot_stand` and `details`; what happens to the DJ goes in the life file.

| field | what it is for |
|---|---|
| `name` | what he is called; the one field every personality needs |
| `worldview` | the one idea the rest hangs on |
| `values` | which of two things wins, so he lands on the same side every day |
| `being_himself` | how he treats people; his faults |
| `reading` | what he looks for in a song, a bit of news or something heavy |
| `communicating` | how he sounds and how he says what he thinks |
| `words` | how he picks his words |
| `never_says` | words that are not him; the program sends a break using one back once |
| `loves`, `cannot_stand` | the sides he takes, the same every day |
| `own_life` | one small detail for rare use, for a DJ with no life file |
| `never` | lines he does not cross |
| `details` | words for persona details; the program rests each for a few breaks after use |
| `tics` | favourite words, rested the same way |

## Life by date

`<persona>_life.md` is who the DJ is outside the booth, dated; the file itself shows the format.
The program works out what that morning finds, and nothing dated that day or after it is ever
sent:

| what the writer gets | from | when |
|---|---|---|
| `age` | the birthday | every request |
| `your_life_now` | the chapters then current | with a story or an own-life break |
| `big_days_behind_you` | days marked `big`, however old | with an own-life break |
| `your_own_life` | one thing from the last three weeks, else somebody in the life | an own-life break |

A chapter's `[word]` (a person, a dog, the pickup) joins `details`, so other breaks are told to
leave it out. Keep real concerts, venues, results and people out: nobody has checked them.
A line must not hint at what follows it ("his first dog" says there is a second).

Show one morning: `uv run --no-sync python experiments/dj/life.py 2003-12-04`
