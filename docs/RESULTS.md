# Problem, upgrades and uplift

Measured on 22 December 2026 on one person's real store (about 1,000 records), on a Mac mini with 24 GB.
The old version is commit `6ae4257` with the store as it was before the upgrade. The new version is commit `f275331`, with the same store after
the repair; the search order changed a little after that. Only totals are published here: the store and the questions are private.

## The problem

The store captured almost everything, but agents did not get enough of it back.

1. **Search missed notes.** Long notes were one record with the title `---`, so a reply had no room for them. Old notes lost rank only
   because they were old. Past sessions were not in the normal search.
2. **The store held noise.** The local model answered in the wrong form, the code accepted the empty result, and a new copy was
   saved each time a session stopped.
3. **Start briefs were often empty.** A folder that was not set up gave an agent nothing, not even the owner's profile.
4. **Private data was all or nothing.** An agent could not ask for it, and could not see that it existed.
5. **Nobody measured it.** There was no test to show that memory helped.

## The upgrades

| Problem | Upgrade |
|---|---|
| Search | Notes are split into parts with the file name as the title. Rank depends on relevance, not on age; if a fact has two versions, the newest wins. Past sessions are in the normal search. Replies hold short extracts. |
| Noise | A simpler form for the local model, a check before each save, and a shelf for blank, repeated and test records. `palace repair` cleans old records and can be undone. Shelved records are deleted after 30 days. |
| Briefs | Each brief has the owner's profile, the last sessions and one live page for the project. |
| Private data | An agent asks for one topic and gives the owner a link. A 6-digit code opens it for one agent, for 24 hours at most. Each use is recorded. |
| Measurement | A nightly test of the search and a weekly report on `/quality`. |
| Local model | Clearer instructions, so that a session card records its result. Any server with the OpenAI API works. |

## The uplift

Results after the upgrade are rounded to the nearest 10%. Low results before it are given as an upper limit: <40% means that the exact result was below 40%. The question sets are small, so read them as a direction and not as an exact score.

| Test | Before | After |
|---|---|---|
| Correct note in the first 3 results, headings that were **not** used to tune the search | <40% | **90%** |
| Correct note in the first 3 results, headings of the kind used to tune it | <40% | **90%** |
| Correct past session in the first 3 results | not in the normal search | **40%** |
| Hand-written questions, agent with access to all open rooms | <50% | **80%** |
| Hand-written questions, agent with access to two rooms | <50% | **50%** |
| Start briefs with content | <40% | **100%** |
| Blank, repeated or test records | about 50% | **<1%** |
| Session cards that record a result | not recorded | **60%** |
| Median time for a search | **<10 ms** | <50 ms |

The local model was also changed, from Llama 3.1 8B to Qwen3.5-9B. It is slower (about 20 s for a summary, not 10 to 15 s), but its summaries hold
more names, numbers and results. Qwen was also tried on two engines, BaseRT 0.6.1 and oMLX 0.8.5.
Both took about 20 s for a summary, too close to name a faster one.

## Limits

- The first two tests use headings as questions, and a heading is in the note. Real questions are harder: see the hand-written questions.
- This is one person's data. There is no comparison with other memory systems yet.
- Search is slower, because it ranks notes, parts and past sessions.
- Past sessions are the weakest part: many of them are still not in the first 3 results.
- Some of the misses in the hand-written questions are private by design; the agent is told that private data exists and can ask.
- Search by meaning (embeddings) is off in these tests.
- A program that runs as your own macOS user can read the files directly. The approval does not stop that.
