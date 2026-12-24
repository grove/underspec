# Build and evaluation plan

[Underspec](../README.md) · Proposed milestones

The project must demonstrate two things: trustworthy computational evidence within a declared model, and measurable added value over a capable coding agent with a good specification-review skill. Test these separately. A useful agent prompt and a few successful examples are insufficient grounds for a standalone tool.

The experiment is intended to falsify the product hypothesis if the evidence warrants it. A coding agent can already call solvers and write tests. We need to demonstrate that a reusable, independently executable engine produces better results or substantially reduces the effort required to achieve them.

## 0. Establish the agent-skill baseline

Before a general engine is built, write a small, provider-independent specification-review skill. Use the review method and authority/source rules in [product design](product.md), and the formal questions in [analysis](analysis.md). An agent equipped with the skill must be allowed to construct and execute its own analyses, including Z3 or exhaustive search. Do not make the baseline wait for or depend on the Underspec CLI.

On the reconnect example, the pricing/order-of-operations example and an intentional-variation control, capture the agent's candidate questions, clauses, assumptions, observables, analysis scripts (if any), missed cases and cost. Include an independently authored reference interpretation and negative control. Record what the agent repeatedly implements or gets wrong; use those observations to prioritize the engine rather than broadening the IR preemptively. These are development cases only, not final evaluation results.

**Exit condition.** The baseline skill is documented and usable by a coding agent with ordinary tools. Its methodology asks for competing permitted outcomes, separate feasibility checks, clarification rechecks, and explicit limits. Fix its version before comparative runs. The engine-assisted variant must use the same review instructions plus access to the CLI; improvements to the methodology itself are made available to both variants.

Proceed through the ordered [implementation roadmap](implementation.md), evaluating the reference engine and the Z3 backend separately from the model translation.

## 1. Implement the IR and reference checker

Start with the [reconnect example](../examples/resume.md). Define a small typed, versioned intermediate representation (IR) and its concrete semantics. Build the local reference checker that can validate a hand-authored model, enumerate responses, export evidence and replay it independently. Implement the four standard analyses (consistency, completeness, underspecification and clarification verification) for tiny finite domains. Keep the Python example as a reference for the expected results.

| Fixture | Expected result |
| --- | --- |
| Checkpoint 7, additive subscriber | Replayed divergence with totals 7 and 12 |
| Same contract, subscriber ignores repeated IDs | Different responses, one observable total of 7 |
| Only checkpoint 7 is protected | Checkpoint 8 still allows totals 7 and 9 |
| Strictly greater than the checkpoint | Exactly one response for each of 6, 7 and 8 |
| Require and forbid event 8 at checkpoint 7 | No valid behavior for that required input, even if other inputs are feasible |
| Contradictory rules for all inputs | Consistency fails; lack of disagreements must not pass the review |
| Original required domain with a missing response at one input | Totality fails independently of pair search |
| Revised rule removes checkpoint 7 from the domain | Clarification fails because it drops the original case |
| Candidate has a fabricated total or nonexistent event | Replay rejects the evidence |
| Empty input domain, unsupported clause or interrupted search | Inconclusive coverage with a reason |

**Exit condition.** All fixtures produce the expected results offline using the same generic checker, without an agent or generated executable test code. A clean checkout can reproduce the disagreement and the revised check from the saved inputs. Changing the order of enumeration preserves the result classes. A candidate invented by an agent or supplied by hand is held to the same replay rules.

## 2. Test whether the model generalizes

Implement a second case without adding a special branch to the search code. Use the [discount and voucher example](product.md#a-second-kind-of-decision) with an order worth 100 dollars. Start with separate readings, one charging $70 and the other $72. Then supply an authoritative rule that fixes the order. The revised review must honor that source.

Add a third case with deliberately unspecified behavior, such as the order of tied records in a response consumed as a set. Change the consumer to one that selects the first record. The same response pair should now have a visible effect. If arbitrary order is explicitly allowed, raise the caller's reliance on order for review.

**Exit condition.** The checker distinguishes variation within a single model, disagreement across readings and a caller depending on intentionally unspecified behavior. Each case has a negative control where a question would waste the reviewer's time.

## 3. Implement Z3 and demonstrate computational leverage

Use the enumerator as an oracle for small cases and implement the selected Z3 backend. Compile the same typed IR into solver expressions; generate standard queries from the model rather than accepting agent-authored executable checkers. Implement SAT witness decoding and independent replay, query-level UNSAT reporting, and UNKNOWN handling. Establish feasibility separately for every input in the initial finite scope. Reject unsupported model constructs visibly.

Run differential tests over models and revisions generated from the supported IR. Include deliberately malformed models, bounded integers at their limits, collection lengths and padding, observer equivalence, an empty input domain, required inputs without outcomes, varied rule combinations and clarification regressions. Require agreement of completed result classes, and independently replay all witnesses. Check that proof of absence of divergent pairs cannot clear a non-total model. A replay mismatch or encoding discrepancy blocks the corresponding verified result.

Create synthetic families of interacting rules with known disagreements, known unique outcomes and inconsistent requirements. Vary the number of rules, inputs and possible responses. Withhold the triggering inputs from the search system.

Measure how many scenarios the engine covers, how long search and replay take, and where the resource limits intervene. Compare the symbolic results with exhaustive enumeration wherever that remains feasible. Retain larger cases with independently justified expected result classes, and require replay for every positive witness. Evaluate feasibility separately from absence of divergence.

**Exit condition.** The engine discovers witnesses on previously unseen models without being told the triggering input or using a case-specific checker. It can distinguish completed negative results from unknowns. Demonstrate a case family where symbolic search materially extends feasible coverage over enumeration within the same budget. If it cannot, investigate the encoding and supported fragment before broadening the product.

## 4. Introduce a coding agent

Give the agent a Markdown spec and selected context. Build the ambiguity-preserving specification compiler: ask the agent to extract obligations, cite exact passages, identify unsupported clauses, preserve unspecified choices, propose a consumer and label assumptions. Check the resulting IR against the hand-authored cases. Keep data, rules and observations inspectable. A provenance or translation review is separate from a successful Z3 check.

Deliberately change one sentence at a time. Specify the boundary, change the meaning of the checkpoint or remove a consumer. Check that the proposal follows the edit. Record missed clauses, invented constraints, unjustified observations and incorrect authority assignments separately from search errors.

**Exit condition.** A reviewer can trace a finding back to the relevant clauses, correct a translation and rerun the check without asking the agent to rebuild the entire review. A relevant omission remains visible in the report.

## 5. Compare with a coding agent alone

Use a small, held-out pilot before expanding to more engines. The following numbers are experimental design choices. There are no results yet.

1. Collect 20 historical spec snapshots taken before a maintainer clarified a consequential behavior. Pair them with 20 controls covering explicit rules, intentional freedom, inconsistent rules and insufficient evidence. Keep development examples out of the pilot.
2. Hide subsequent discussions, fixes and tests. Freeze the accessible context at each snapshot. Keep related revisions in the same split. Record the original decision and acceptable alternate phrasings before either system runs.
3. Compare the same capable agent in at least two primary conditions: with the fixed specification-review skill and ordinary engineering tools (including the ability to generate and execute its own analyses and call available solvers), and with the identical skill plus Underspec. Optionally include an ordinary agent without the skill to measure the methodology itself, and a replay condition with accepted decisions from a prior revision to measure the persistent-artifact advantage. Keep these contrasts separate: gains from the skill alone are not evidence for the engine. Give paired primary conditions the same source material, time and model budget. Ask both for concrete cases, consequences and at most three questions. Record total compute, human setup and reviewer effort. Do not compare against an intentionally weak prompt or deny the baseline tools it could normally use.
4. Shuffle and anonymize the reports. Have two reviewers independently mark useful decisions, redundant questions, false alarms and missed context. Resolve disagreements with a maintainer. A valid new question can be useful even when it was absent from the historical discussion.
5. Apply each accepted clarification. Check whether the intended outcome remains possible, the unwanted alternative disappears and neighboring cases still work. For accepted variation, check that the allowed alternatives remain possible.

### Isolate the engine's contribution

For a subset of tasks, freeze the same reviewed model, scope and observer for both conditions. Compare what an agent can establish through its own reasoning and tools with what the engine establishes. This separates the value of computational search from the quality of AI extraction. Record overlooked combinations, justified negative results, unresolved feasibility checks, completion limits and false claims. Also track whether accepted decisions can be replayed after a revision without a model call or custom analysis code.

### What to measure

| Measure | How to count it |
| --- | --- |
| Historical decisions recovered | Snapshots where the known decision appears in the first three questions, out of 20 |
| Useful questions | Distinct, actionable decisions divided by all questions surfaced |
| Unnecessary interruptions | Controls where reviewers were asked to settle a question already answered or intentionally left open |
| Evidence integrity | Findings that replay successfully divided by all findings presented as checked |
| Coverage | Cases attempted, completed, unsupported or inconclusive, by cause, including independently justified negative results |
| Engine contribution | Additional checked decisions or stronger justified coverage attributable to use of the engine on the same model |
| Persistence | Accepted decisions that can be replayed and rechecked on revised models with no model calls or bespoke checker code |
| Review cost | Reviewer minutes, elapsed time and model cost per accepted decision |

Report paired wins and losses. Keep abstentions in the denominator for historical recovery. Count an incorrect claim of completeness separately from a missed question. Reviewers should see the actual cases behind any aggregate.

### When to keep building

Set the pilot thresholds before opening the held-out cases. A proposed initial bar is at least three more historical decisions recovered than the strong baseline, no increase in unnecessary interruptions on controls, and successful replay of every engine claim labeled checked. Require an offline recheck of accepted decisions on revised models and evidence that at least some gains are attributable to the engine. Review cost per useful decision with the teams that supplied the cases.

An alternative explicitly preregistered success criterion could be equal discovery quality with materially lower time, cost or human effort and stronger reproducible evidence. Do not change the criteria after seeing the results.

Only after the Z3-based engine and extraction workflow demonstrate incremental value should we invest in Alloy, TLA+ backends (Apalache or TLC) or more ambitious temporal analysis. Evaluate self-composition, observation alignment and replay independently for those extensions.

This is a directional pilot, not a proof of market demand. If Underspec cannot deliver material incremental value over the strong agent baseline, do not expand it as a standalone product. Keep useful prompts, fixtures and solver recipes as a skill or library instead. If translation errors dominate, improve the model review step before increasing search power.
