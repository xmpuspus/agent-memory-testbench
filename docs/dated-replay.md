# Dated memory replay

What did the agent remember at the time? That is a different question from
what was true on the date being asked about. This replay keeps those two
clocks separate.

From this checkout, install the package and run:

```bash
pip install -e .
memory-arena replay
memory-arena replay --fixture path/to/fixture.json --top-k 3
```

The default fixture is bundled with the package. Replay itself needs no keys,
download, server, vendor SDK calls, or durable external store. The command
prints JSON to stdout: exit 0 when every case matches, 1 on a failed case or
mismatch, 2 on an invalid fixture. The historical snapshot and its results
are unchanged.

## What gets into memory

- Each record has a source session ID and a turn ID. Records without both a
  publication and an ingest date never enter the replay store. Both dates
  must be on or before the cutoff, even for another turn in the same session.
- Build a new store per case before recall. The receipt hashes the full
  cutoff-eligible record list, sorted by evidence ID. Append an unseen
  future turn and the digest and retrieval results stay the same.
- The date asked about must fall in the effective window (start inclusive,
  end exclusive). The metadata reference selects the uniquely latest
  published applicable record for the exact subject, or abstains. A
  publication tie is ambiguous even if the ingest dates differ.
- A failed store is not an abstention. Failed cases never earn credit for
  a gold answer of "not enough evidence."

A renewal can move from 30 to 60 days effective October 1, be published
October 12, and only reach memory October 15. Ask about October 5 with a
cutoff on October 13 and replay abstains. Move the cutoff to October 16
and the receipt can cite the 60-day turn. Ask about September 30 instead
and it points to the 30-day turn.

## Reading receipts

The shared core records case, cutoff, target date, eligible-input SHA-256,
decision status, value, and evidence/session/turn citation. The
`lexical_candidates` field is a separately measured positive-IDF BM25 view
of the same observed turns. Session and turn hits are measured separately
at the requested depth; null means no applicable gold citation to score, or
a failed run. The metadata reference does not use lexical top-k to pick its
answer. It reads all eligible turns and does not produce model-generated text.

The 24 cases are deliberately authored examples with known ground truth.
They check a dated recall contract, not real-world accuracy, latency, cost,
or performance across memory vendors. Unknown dates in real logs should
remain unknown. Keep whole fact families together when holding out cases
for later evaluation.
