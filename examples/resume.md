# Does a checkpoint include the event it names?

[Underspec](../README.md) · Worked example

This is a fictional contract and a runnable, hand-written model. It shows what a deterministic checker should establish. The translation from English is visible so you can challenge it. A coding agent could easily reason through or reproduce this tiny example. It is a reference fixture for a future general-purpose checker, not evidence that Underspec outperforms a coding agent on realistic specifications.

## The contract

> **R1** On reconnect, the client supplies a checkpoint.
>
> **R2** The server must send every event with a higher ID and no event with a lower ID.
>
> **R3** Response IDs must be strictly increasing.

We are reviewing one complete response over a fixed log. There are no writes, disconnects or retention changes during the response. Each stored ID identifies one immutable event. The response can only contain stored events. These are modeling assumptions for this example.

| Event ID | Effect on the counter |
| --- | ---: |
| 7 | +5 |
| 8 | +2 |

The example subscriber starts at zero and has applied every event through its checkpoint. It adds each value it receives, even on a repeat. This describes one subscriber. R1–R3 say nothing about how clients apply events.

## Predict the response

For checkpoint 7, each of these checks succeeds for both `[8]` and `[7, 8]`.

| Clause | Check |
| --- | --- |
| R1 | The request supplies 7 in both runs. |
| R2, higher | Both responses include 8. |
| R2, lower | Neither contains an ID below 7. |
| R3 | Each adjacent pair, if any, increases strictly. |

The subscriber starts at 5. It adds either 2 or 5 + 2. Both responses obey the model, but the second counts event 7 twice.

## Run the check

Copy the block into a Python 3 file and run it. It uses no dependencies. We allow three checkpoint positions. Position 6 means the subscriber has yet to apply either event. With two stored IDs, strict ordering limits a valid response to at most two events. The search tries all seven sequences of lengths zero through two, including repeats and reversals.

```python
from itertools import product

events = {7: 5, 8: 2}
checkpoints = (6, 7, 8)
responses = [
    seq for n in range(len(events) + 1)
    for seq in product(events, repeat=n)
]

def allowed(c, seq):
    higher = all(i in seq for i in events if i > c)
    no_lower = all(i >= c for i in seq)
    increasing = all(a < b for a, b in zip(seq, seq[1:]))
    return higher and no_lower and increasing

def total(c, seq):
    applied = sum(value for i, value in events.items() if i <= c)
    return applied + sum(events[i] for i in seq)

def review(extra_rule):
    results = {}
    for c in checkpoints:
        results[c] = {
            seq: total(c, seq)
            for seq in responses
            if allowed(c, seq) and extra_rule(c, seq)
        }
    return results

original = review(lambda c, seq: True)
weak_fix = review(lambda c, seq: c != 7 or 7 not in seq)
clarified = review(lambda c, seq: c not in seq)

assert original[7] == {(8,): 7, (7, 8): 12}
assert weak_fix[7] == {(8,): 7}
assert weak_fix[8] == {(): 7, (8,): 9}
assert clarified == {6: {(7, 8): 7}, 7: {(8,): 7}, 8: {(): 7}}
for c in checkpoints:
    for seq in original[c]:
        # A second subscriber ignores events it has already applied.
        fresh = tuple(i for i in seq if i > c)
        assert total(c, fresh) == 7
    print(c, sorted(original[c].values()), "->", sorted(clarified[c].values()))
```

Each line shows the checkpoint, the possible totals before the clarification and the possible totals afterward.

```text
6 [7] -> [7]
7 [7, 12] -> [7]
8 [7, 9] -> [7]
```

## Decide what the API promises

**May the server replay the checkpoint event?** Two reasonable answers lead to different work.

**No.** Suppose the API owner wants this subscriber to be safe from boundary replays. Replace R2 with “Send exactly the stored events whose IDs are strictly greater than the checkpoint.” Keep R3. Over this domain that is equivalent to adding `c not in seq`. The test should assert the entire ordered response.

| Checkpoint | Expected response | Reason |
| ---: | --- | --- |
| 6 | `[7, 8]` | Both events are due. |
| 7 | `[8]` | The boundary event is excluded. |
| 8 | `[]` | Nothing newer exists. |

The weak fix in the script protects only checkpoint 7. The original example would pass, yet a client resuming at 8 could still reach 9. This is why every clarification gets a fresh search.

**Yes, replay is optional.** Make that permission explicit. Test that the subscriber ignores IDs it has already applied. The last loop checks this second subscriber against every allowed response. The sequences still differ, but all totals are 7. An audit log that records every delivery might still care about the difference. Scope the decision to the observation that the owner reviewed.

## What this leaves open

The example says nothing about a crash between applying an event and persisting its checkpoint, or about a checkpoint that has expired under a retention policy. An exclusive boundary alone cannot guarantee exactly-once effects. Those questions need their own scenarios.

[How the general check works](../docs/analysis.md) · [How to build the first version](../docs/evaluation.md)
