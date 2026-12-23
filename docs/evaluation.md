# Build and evaluation plan

[Underspec](../README.md) · Proposed milestones

The project has two things to demonstrate. First, a reviewer can trust a reported disagreement within its stated model. Second, finding those disagreements helps people settle decisions they would otherwise miss. Test these claims separately.

## 1. Reproduce a decision without AI

Start with the [reconnect example](../examples/resume.md). Build the smallest local checker that can read a hand-authored finite model, enumerate responses, export the evidence and replay it independently. Keep the Python example as a reference for the expected results.

| Fixture | Expected result |
| --- | --- |
| Checkpoint 7, additive subscriber | Replayed divergence with totals 7 and 12 |
| Same contract, subscriber ignores repeated IDs | Different responses, one observable total of 7 |
| Only checkpoint 7 is protected | Checkpoint 8 still allows totals 7 and 9 |
| Strictly greater than the checkpoint | Exactly one response for each of 6, 7 and 8 |
| Require and forbid event 8 at checkpoint 7 | No valid behavior for that required input |
| Revised rule removes checkpoint 7 from the domain | Clarification fails because it drops the original case |
| Candidate has a fabricated total or nonexistent event | Replay rejects the evidence |
| Empty input domain, unsupported clause or interrupted search | Inconclusive coverage with a reason |

**Exit condition.** All fixtures produce the expected results offline. A clean checkout can reproduce the disagreement and the revised check from the saved inputs. Changing the order of enumeration preserves the result classes.

## 2. Test whether the model generalizes

Implement a second case without adding a special branch to the search code. Use the [discount and voucher example](product.md#a-second-kind-of-decision) with an order worth 100 dollars. Start with separate readings, one charging $70 and the other $72. Then supply an authoritative rule that fixes the order. The revised review must honor that source.

Add a third case with deliberately unspecified behavior, such as the order of tied records in a response consumed as a set. Change the consumer to one that selects the first record. The same response pair should now have a visible effect. If arbitrary order is explicitly allowed, raise the caller's reliance on order for review.

**Exit condition.** The checker distinguishes variation within a single model, disagreement across readings and a caller depending on intentionally unspecified behavior. Each case has a negative control where a question would waste the reviewer's time.

## 3. Introduce a coding agent

Give the agent a Markdown spec and selected context. Ask it to extract obligations, cite exact passages, propose a consumer and identify assumptions. Check the resulting model against the hand-authored cases. Keep data, rules and observations inspectable.

Deliberately change one sentence at a time. Specify the boundary, change the meaning of the checkpoint or remove a consumer. Check that the proposal follows the edit. Record missed clauses, invented constraints, unjustified observations and incorrect authority assignments separately from search errors.

**Exit condition.** A reviewer can trace a finding back to the relevant clauses, correct a translation and rerun the check without asking the agent to rebuild the entire review. A relevant omission remains visible in the report.

## 4. Compare with a coding agent alone

Use a small, held-out pilot before expanding to more engines. The following numbers are experimental design choices. There are no results yet.

1. Collect 20 historical spec snapshots taken before a maintainer clarified a consequential behavior. Pair them with 20 controls covering explicit rules, intentional freedom, inconsistent rules and insufficient evidence. Keep development examples out of the pilot.
2. Hide subsequent discussions, fixes and tests. Freeze the accessible context at each snapshot. Keep related revisions in the same split. Record the original decision and acceptable alternate phrasings before either system runs.
3. Compare a well-prompted agent with access to ordinary coding tools against the same agent with Underspec. Give both the same source material, time and model budget. Ask both for concrete cases, consequences and at most three questions. Record total compute and reviewer effort.
4. Shuffle and anonymize the reports. Have two reviewers independently mark useful decisions, redundant questions, false alarms and missed context. Resolve disagreements with a maintainer. A valid new question can be useful even when it was absent from the historical discussion.
5. Apply each accepted clarification. Check whether the intended outcome remains possible, the unwanted alternative disappears and neighboring cases still work. For accepted variation, check that the allowed alternatives remain possible.

### What to measure

| Measure | How to count it |
| --- | --- |
| Historical decisions recovered | Snapshots where the known decision appears in the first three questions, out of 20 |
| Useful questions | Distinct, actionable decisions divided by all questions surfaced |
| Unnecessary interruptions | Controls where reviewers were asked to settle a question already answered or intentionally left open |
| Evidence integrity | Findings that replay successfully divided by all findings presented as checked |
| Coverage | Cases attempted, completed, unsupported or inconclusive, by cause |
| Review cost | Reviewer minutes, elapsed time and model cost per accepted decision |

Report paired wins and losses. Keep abstentions in the denominator for historical recovery. Count an incorrect claim of completeness separately from a missed question. Reviewers should see the actual cases behind any aggregate.

### When to keep building

Set the pilot thresholds before opening the held-out cases. A proposed bar is at least three more historical decisions recovered than the baseline, no increase in unnecessary interruptions on controls, and successful replay of every claim labeled checked. Review the extra time per useful decision with the teams that supplied the cases.

This is a directional pilot. If both approaches uncover the same decisions, keep the useful prompts and fixtures and reconsider the cost of a dedicated engine. If translation errors dominate, improve the model review step before increasing search power.
