# Underspec

**Find the gaps in your specification before they become bugs in your software.**

Underspec aims to make software specifications precise, consistent and sufficiently complete for their intended purpose, before humans or AI agents implement them.

In specification-driven development, the specification is the source of truth. As coding agents take on more implementation work, an ambiguous or incomplete specification can lead to software that passes every test yet behaves differently from what its authors intended.

Underspec asks a fundamental question:

> If two competent engineers or AI agents independently implemented this specification, where could they produce materially different behavior while both satisfying the requirements?

## What Underspec aims to do

- **Discover** missing requirements, ambiguities and contradictions.
- **Demonstrate** their consequences with concrete, reproducible examples.
- **Resolve** consequential uncertainty by asking targeted questions of the specification's authors.
- **Verify** that clarifications preserve intended behavior and rule out unwanted alternatives.
- **Preserve** resolved decisions as executable checks that can be rerun as the specification evolves.

Underspec combines AI-assisted interpretation of specifications with deterministic analysis engines. Agents propose models and identify relevant consequences. The engines search for disagreements and check the evidence against those models. Authors decide what the software should do.

The aim is to make specification verification a routine part of software development, alongside testing and static analysis. A good specification settles the decisions that matter while leaving room for legitimate implementation choices.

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
