# Problem, upgrades and uplift

Measured on 22 December 2026 on one person's real store (about 1,300 active records, 154 agent sessions), on a Mac mini with 24 GB.
The old version is commit `6ae4257` with the store as it was before the upgrade. The new version is this one, with the same store after
the repair. Only totals are published here: the store and the questions are private.

## The problem

The store captured almost everything, but agents got little of it back.

1. **Search missed notes.** Long notes were one record with the title `---`, so a reply had no room for them. Old notes lost rank only
   because they were old. Past sessions were not in the normal search.
2. **Half of the store was noise.** The local model answered in the wrong form, the code accepted the empty result, and a new copy was
   saved each time a session stopped.
3. **Start briefs were empty.** A folder that was not set up gave an agent nothing, not even the owner's profile.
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

| Test | Before | After |
|---|---|---|
| Correct note in the first 3 results, headings that were **not** used to tune the search | 13 of 67 (19%) | **58 of 67 (87%)** |
| Correct note in the first 3 results, headings of the kind used to tune it | 39 of 145 (27%) | **127 of 145 (88%)** |
| Correct past session in the first 3 results | 0 of 41 | **17 of 41 (41%)** |
| Hand-written questions, agent with access to all open rooms | 6 of 15 | **12 of 15** |
| Hand-written questions, agent with access to two rooms | 6 of 15 | **8 of 15** |
| Start briefs with content, 6 project folders | 1 of 6 | **6 of 6** |
| Blank, repeated or test records | 721 of 1,348 (53%) | **6 of 1,049 (0.6%)** |
| Session cards that record a result | 0 of 147 | **95 of 148 (64%)** |
| Session summaries that are not empty, 8 sessions, same model (Llama 3.1 8B) | 0 of 8 | **8 of 8** |
| Median time for a search | **5 ms** | 38 ms |

The local model was also changed, from Llama 3.1 8B to Qwen3.5-9B. It is slower (about 19 s for a summary, not 14 s), but its summaries hold
more names, numbers and results. Qwen was also tried on two engines, with the same 8 sessions, two runs each: BaseRT 0.6.1 took 18.6 s and 20.5 s
for a summary, and oMLX 0.8.5 took 25.7 s and 18.6 s. That is too close to name a faster one.

## Limits

- The first two tests use headings as questions, and a heading is in the note. Real questions are harder: see the hand-written questions.
- This is one person's data. There is no comparison with other memory systems yet.
- Search is slower, because it ranks notes, parts and past sessions.
- Past sessions are the weakest part: more than half of them are not in the first 3 results.
- Two of the misses in the hand-written questions are private by design; the agent is told that private data exists and can ask.
- Search by meaning (embeddings) is off in these tests.
- A program that runs as your own macOS user can read the files directly. The approval does not stop that.
