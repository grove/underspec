# Underspec

**Find the decisions your spec leaves to the implementer.**

A coding agent can write a feature and a passing test suite around the same mistaken assumption. How do you catch it before either gets written?

Underspec is a proposed review tool for spec-driven development. Its job is to find a concrete input where two behaviors fit the written rules, show who would see a different result and turn that difference into a question for the spec author.

**Status** · Design stage. There is no installable CLI yet. You can [run the worked example](examples/resume.md) with Python's standard library.

## Would you send event 7 again?

Consider this streaming API contract.

> On reconnect, the client supplies a checkpoint. The server must send every event with a higher ID and no event with a lower ID. Response IDs must be strictly increasing.

A subscriber adds every value it receives to a counter. It applies event 7 (+5), saves checkpoint 7 and disconnects. Event 8 (+2) arrives while it’s offline. Both events are still available when it reconnects with the counter at **5**.

| Response | Follows the stated rules? | Counter after reconnect |
| --- | --- | ---: |
| Send event 8 | Yes | 7 |
| Send events 7 and 8 | Yes | 12 |

The spec covers higher and lower IDs. It says nothing about equality. A test that only checks for the presence of event 8 passes in both cases.

The reviewer has one decision to make. **May the server replay the checkpoint event?**

If the answer is no, the reviewer can approve a one-line change and a test.

> Send exactly the events whose IDs are strictly greater than the checkpoint, in increasing ID order.

```text
Given stored event IDs [7, 8]
When the client resumes from 7
Then the complete response is [8]
```

If replay is intentional, the subscriber may need to ignore duplicates. A client that already does so would end at 7 in both cases. Knowing who consumes the result changes which questions are worth asking.

## How a review would work

1. **Read the contract.** Start with a Markdown spec. Use selected tests and callers to understand consequences. Keep their assumptions visible.
2. **Find a disagreement.** Hold the inputs fixed and search for two allowed outcomes. Show the exact clauses, the smallest useful example found and what changes for the caller.
3. **Record the decision.** Approve a rule, explicitly allow both outcomes or leave the question open.
4. **Check the edit.** Replay the example and nearby cases. Verify that the new rule still permits the intended behavior and excludes the unwanted one.

A checker can establish what a model permits. People still decide whether that model captures their intent. Finding no disagreement within a search limit gives no guarantee beyond that limit.

## Project documents

| Start here | What it covers |
| --- | --- |
| [Worked example](examples/resume.md) | Run the check, try a weak fix and see why it fails |
| [Product design](docs/product.md) | Who gets asked, which decisions matter and what gets committed |
| [Analysis](docs/analysis.md) | How to check a disagreement and verify a clarification |
| [Architecture](docs/architecture.md) | Agent and checker responsibilities, proposed CLI and replay format |
| [Build and evaluation plan](docs/evaluation.md) | First milestones and a comparison with a coding agent alone |

## Contributing

The most useful contribution today is a small, shareable spec that once led two people to build different things. Include the original wording, one input, both outcomes and the decision that settled it. Cases where either outcome was fine are just as valuable.

[Apache License 2.0](LICENSE)
