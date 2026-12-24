# Product design

[Underspec](../README.md) · Proposal

## The review we want

A maintainer opens a pull request changing a contract. A coding agent will implement it once the team agrees on the behavior. Before then, the maintainer wants to know **which decisions two careful implementers could make differently, and who would notice**.

The unit of review is a decision. Ten examples exposing the same missing boundary rule should lead to one question. If the author answers it, the next reviewer should be able to see exactly what changed and why.

The immediate user is a coding agent preparing to implement a Markdown specification. The human user is the specification author or maintainer responsible for the decisions. API contracts, event-stream boundaries and bounded business rules (pricing, eligibility, tie-breaking) are the initial target. A good starting case fits one operation, a short history and an outcome a reviewer can describe in a sentence. Questions about taste, architecture or the quality of prose fall outside this scope.

### Default workflow before implementation

1. The agent invokes a reusable specification-review skill on selected source files. Identify authoritative obligations, missing decisions, intended freedoms and relevant observers; label assumptions and unsupported clauses.
2. The agent proposes a declarative model for the supported clauses. Do not encode an inferred default merely to make the model deterministic. Show what the model covers; a human can correct or approve the translation.
3. The agent invokes the local engine to search for permitted disagreements and missing behaviors. Use the engine's JSON evidence to explain the consequences and group them into at most three material questions. Agent-only findings are hypotheses, not checked findings.
4. The owner selects a rule, accepts variation, corrects the model or defers. The agent proposes a prose clarification and an acceptance example, then rechecks the original scope. Keep the evidence and approved decision with the specification.
5. Begin implementation when the owner accepts the remaining uncertainty. On later revisions, rerun the frozen decisions locally or in CI; a changed source digest requires model review, not a fresh implicit interpretation.

The skill is useful even when the engine cannot model a clause. It must remain usable with ordinary coding tools and direct solver calls, both as a practical fallback and as the strong comparison baseline. The initial distribution is a repository-hosted skill and Python CLI, not a new agent, hosted service, IDE extension or UI.

## Why this warrants a tool

A well-prompted coding agent is the baseline, including an agent that can write and execute custom analyses. Underspec's defensible capability is a general search and replay engine that can be applied to new specifications without the agent implementing a new checker for every case.

Every feature must advance at least one of these goals.

- Find consequential combinations that an agent's reasoning and selected tests overlook, by searching a declared space of allowed behavior.
- Provide checkable evidence for each claim, including the scope of any complete search and explicit unknowns for incomplete checks.
- Check the effect of a clarification over more than the example that motivated it.
- Preserve versioned, executable decisions that can be rerun locally or in CI with no further model calls.

An agent may suggest a question before a model is available. Label it as an unverified hypothesis. A checked finding requires an actual result from the fixed engine. Agent-generated prose, a second agent agreeing or a passing bespoke test is insufficient on its own. A useful question can still be valuable when no formal model is available, but it must not acquire a verification status.

Human attention is the scarce resource. The product must improve the number of consequential decisions settled per unit of review effort, rather than simply generating more questions. We will test this against a strong agent baseline before investing in broader language support, additional backends or UI polish. If the engine adds no material value beyond a reusable skill, reconsider the standalone product.

## The product layer around mathematical verification

Start with Z3 for constraint solving, plus exhaustive enumeration as a reference. Existing solvers answer formal queries. Underspec must establish which queries to ask, how to represent an unresolved decision without inventing a rule, and which observable differences matter. See the [architecture](architecture.md#what-underspec-must-build).

A central challenge is ambiguity-preserving compilation. An agent may read a sentence, infer a sensible default and encode it as though the author had specified it. That can eliminate the very ambiguity we are trying to discover.

Require every modeled obligation to trace to an authoritative clause or an approved decision. Distinguish assumptions needed to make analysis possible from requirements imposed by the source. Where the text defines a range of allowed choices, keep the range open. Where interpretations differ, retain alternative models for review. Where the compiler cannot express a requirement, show it in coverage. An unmodeled clause must never be silently treated as absent from the real contract.

The reviewer receives checked disagreements, not just solver assignments. Underspec must explain why they matter to a consumer, prioritize genuine decisions, propose clarifications and preserve accepted decisions as executable checks. No amount of solver performance establishes whether the model reflects the author's intent.

## What counts as evidence

The reviewer selects the spec and any other sources that define the contract. A review can start with a single Markdown file before any implementation exists.

| Source | Role | Example |
| --- | --- | --- |
| Selected requirements and approved decisions | Define the rules in scope | A resume response must include newer events |
| Supplied tests, callers and current code | Show how a choice could affect somebody | A counter increments once per delivery |
| Modeling assumptions | Make a small investigation possible | The log stays fixed during a response |
| Explicitly permitted variation | Describes freedom the owner wants to keep | A delivery may repeat if the consumer handles it |

A test gains authority only when the owner designates it as part of the contract. A change often aims to replace existing behavior. Inferring a rule from the very implementation under review could hide the decision the author needs to make.

Keep exact source excerpts and locations with every rule. If two authoritative sources conflict, show both. If a source is missing, mark that part of the review incomplete. Never silently settle either case by following the current code.

## A review comment

The [reconnect example](../examples/resume.md) could produce this comment on a spec change.

> **May the server send the checkpoint event again?**
>
> With stored IDs 7 and 8, a client resuming from 7 can receive either `[8]` or `[7, 8]` under R1–R3. R2 covers higher and lower IDs. R3 permits both ordered responses.
>
> The example subscriber has already applied event 7. Replaying it changes the final counter from 7 to 12. This assumes a fixed log and a subscriber that adds every delivery.
>
> Should the server exclude the checkpoint, always include it when available, or allow either response? Another policy is possible too.

The reviewer can inspect the model, replay the case or challenge an assumption. The observation matters. If the only relevant subscriber ignores repeated IDs, there is no reason to interrupt the author about the final counter value.

## Deciding what to surface

Prefer an observed consequence in a supplied caller over a hypothetical one. A hypothetical consequence is still useful for a new feature if the report labels it clearly. Suppress purely internal differences unless a selected observation makes them relevant.

| Situation | Review action |
| --- | --- |
| Two allowed responses change the caller's outcome | Ask for a decision and show both outcomes |
| A caller assumes a guarantee the contract expressly declines | Ask whether the caller must adapt |
| The owner explicitly accepts the variation for this caller | Keep the decision visible on replay and skip the question |
| Two plausible readings of a term diverge | Quote the term and ask which reading applies |
| A required case has no allowed response | Show the conflicting rules or suspect assumptions |
| A relevant clause cannot be modeled | State what remains unknown and why |

For the first evaluation, present at most three questions per review. Group by the decision that would resolve them. Keep the other examples and coverage limits available for inspection. An interrupted review must stay visible even when the question budget is full.

## What survives a review

A reviewer can **choose a rule**, **allow variation**, **correct the model** or **defer**. An agent may propose an answer. Only a person authorized to change the contract can settle it.

For a chosen rule, propose a small spec edit and an acceptance example. Keep the original disagreement as a fixture. Run the [clarification checks](analysis.md#checking-a-clarification) against the proposed model. The reviewer checks that the prose, example and model agree before committing them together.

For allowed variation, record which outcomes are permitted, for which consumer and observation, under which assumptions. A later review that adds a different consumer must reconsider the impact. Deferral leaves the question open. Correcting the model invalidates the old result and starts a new check.

## A second kind of decision

A ticket says “Apply a 20% member discount and a $10 voucher. Both apply to this order.” On a $100 order, one reader applies the percentage first and charges $70. Another subtracts the voucher first and charges $72.

The question is which amount the percentage applies to. If the agent wrote two separate formulas to produce those answers, the report should call them *competing readings*. The result becomes a checked disagreement in one model only if the reviewed rules actually leave the order open. An existing pricing policy that specifies the base amount might settle the question immediately.

## Related work

- [GitHub Spec Kit’s clarification workflow](https://github.com/github/spec-kit/blob/main/templates/commands/clarify.md) asks focused questions and writes the answers back into the spec.
- [Distinguishing inputs](https://www.microsoft.com/en-us/research/podcast/program-synthesis-and-the-art-of-programming-by-intent-with-dr-sumit-gulwani/) expose disagreements between candidate programs that already match the examples.
- [IronSpec](https://www.usenix.org/conference/osdi24/presentation/goldweber) applies testing techniques to formal specifications themselves.
- [Specular](https://github.com/specular-org/Specular) applies TLA+ model checking to discover violations of correctness guarantees in system code.
- [Verifying Hyperproperties With TLA](https://www.cs.cornell.edu/info/people/fbs/publications/hyper-2ieee.pdf) describes mathematical techniques including self-composition for comparing multiple executions.

Underspec combines these ideas around a question we can [evaluate](evaluation.md). Does showing the consequence for a specific caller, then replaying the decision against future revisions, help maintainers settle more real questions with less review effort?
