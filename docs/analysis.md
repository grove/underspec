# Checking a specification for missing decisions

[Underspec](../README.md) · Proposed analysis semantics

## The computational capability

Given a validated model, the engine must search over admissible scenarios and allowed behaviors, rather than checking only the examples an agent has proposed. For supported fragments, exhaustive enumeration or a sound constraint-solving backend can determine whether a pair of permitted but observably different behaviors exists. This is the capability the product must contribute to an agent's workflow.

Positive results require concrete replayable witnesses. Negative results require a completed exhaustive search or an appropriately justified solver result for the exact query and bounds. A finite witness proves existence within the supplied model. It does not prove the adequacy of the English-to-model translation, or guarantee global implementability. Every solver result is conditional on the soundness of the encoding and backend.

A human or an agent can suggest candidate witnesses, but neither can assign a checked verdict. The same versioned engine must be able to validate or reject the candidates. No model-provider call may be needed to check a frozen model.

## Two claims with different evidence

**One model permits two outcomes.** A single set of constraints admits two behaviors for the same scenario. A checker can establish this by replaying both. We call the pair and its shared input a *witness*.

**Two readings disagree.** Two translations of a clause produce different outcomes. Even if both translations are executable, a reviewer still needs to establish which reading is faithful to the source.

Keep these claims separate in reports. A model may omit a crucial rule or encode a choice the author never made. Neither claim establishes what an author intended. Two allowed responses for one input also say nothing about whether two complete implementations can satisfy every requirement.

## What stays fixed

Define four things before searching.

| Symbol | Meaning | Reconnect example |
| --- | --- | --- |
| `x` | One admissible scenario, including initial state, request and external events | Log `[7, 8]`, checkpoint 7, starting total 5 |
| `b` | A candidate response or finite execution trace | `[7, 8]` |
| `allows(x, b)` | All modeled obligations hold, including valid state transitions | Every newer ID, no older ID, strict order |
| `observe(x, b)` | The result a named consumer cares about | Final counter value |

The default comparison is equality of observations. A reviewer may instead define a precise equivalence rule, such as treating permutations as equal for an unordered result. Use the same consumer, initial state and rule in both runs. The observation must be defined for every accepted behavior being compared.

For a stateful model, derive the initial state from a declared start state and a valid prefix, or label it as an assumed starting point. Share external events such as clock readings and cancellations. If the scheduler is part of the environment, hold it fixed. If the API deliberately leaves scheduling open, represent those choices in the behavior. Document which convention applies.

## The search

For a fixed model, look for any `x`, `a` and `b` satisfying all of the following.

```text
in_scope(x)
allows(x, a)
allows(x, b)
different(observe(x, a), observe(x, b))
```

The [worked example](../examples/resume.md) uses the same log and checkpoint on both sides. Each behavior meets the same three clauses. A subscriber that sums every delivery distinguishes the pair, while a subscriber that ignores duplicates does not.

The first implementation can enumerate a small, finite domain. For each required input, collect the valid outputs and group them by observation. Two or more groups provide a witness. After an exhaustive search, one group means any modeled differences are immaterial to this observer. Zero groups need investigation.

A symbolic backend can instead represent both behaviors as variables subject to the same rules and search directly for a satisfying assignment to the disagreement query. It must not require the agent to identify the problematic rule combination in advance. A satisfiable result yields a concrete pair to replay. An unsatisfiable result establishes absence of that disagreement only under the encoded constraints. An unknown result establishes neither. Check feasibility for required inputs separately: a model that admits no behaviors also admits no disagreeing pair. Where complete feasibility analysis is not supported, the overall coverage must remain incomplete, even if the disagreement query is unsatisfiable.

For a fixed model, engine version and completed search, result classes and coverage must be reproducible without AI. Witness selection can vary across backends, so each accepted witness must replay independently. When resource limits interrupt a run, record what completed rather than claiming a deterministic clean verdict.

To reduce noise, first prefer short histories, then fewer entities and smaller values, with a stable tie-break. Replay every reduction. Claim a smallest witness only if the search checked every smaller candidate under the stated ordering. Keep a larger witness if it explains a real caller's behavior more clearly.

## Reporting results

Record results per scenario and observation. A report can contain a checked example, a missing behavior elsewhere and incomplete coverage at the same time.

| Result | Evidence required |
| --- | --- |
| `divergence` | Two valid, replayed behaviors in one model yield different observations |
| `no_behavior` | A required input is admissible and a completed exhaustive search or sound unsatisfiability check finds no valid behavior in bounds |
| `no_divergence` | At least one valid behavior exists and a complete bounded search or sound solver check excludes differing observations |
| `inconclusive` | The relevant check could not finish or its prerequisites failed |

For competing readings, run each model separately. Use `reading_conflict` when the two sets of possible observations for the same input are nonempty and disjoint. Attach both translations. Proving disjointness requires exhausting those sets or an equivalent proof. Two sampled answers alone cannot establish it. When the sets overlap, report any verified difference in what each reading permits without implying that they must disagree.

An empty input domain, unsupported relevant clause, undefined observation, failed replay or exhausted budget cannot produce a clean result. A partial search can report a replayed witness with an explicit coverage warning. Lack of a behavior within a short trace bound might simply mean the trace needs to be longer. Avoid claiming contradictory requirements without isolating the conflicting rules and checking the assumptions.

Every report lists the analyzed revision, excluded clauses, scope, bounds and completion status. An observation that never varies, even under a known meaningful change, warrants a review of the observer itself.

## Checking a clarification

Re-run the original case under the proposed edit, then search the original domain afresh. For a clarification intended to narrow behavior, require all of the following.

1. The original input remains admissible. All previously required inputs still have at least one legal response.
2. The chosen behavior remains allowed. The rejected behavior is excluded by the revised rule.
3. The new rule introduces no previously forbidden behaviors within the original bounds.
4. The approved rule holds across the original domain for the targeted decision. Keep unrelated freedoms intact. If the reviewer chose only a single example, label the result as local to that example.

An intentional domain or behavior expansion deserves its own review. If both responses are expressly allowed, record that permission and test how the consumer handles each one. Do not force a unique response merely to clear a finding.

For checkpoint 7, forbidding the literal ID 7 on that request passes the first example. Checkpoint 8 still admits both an empty response and a repeat of 8. The general strict boundary rule closes both cases. An edit that forbids reconnect altogether also eliminates the disagreement, but fails the first check.

## Limits of the first model

A single finite response is enough for boundary rules, ordering, tie-breaking and some policy choices. Claims about eventual delivery, arbitrary concurrency or unbounded histories need other methods. Report those obligations as uncovered. A future solver backend must preserve the same interpretation of inputs, observations and bounds and produce examples the replay checker can validate.
