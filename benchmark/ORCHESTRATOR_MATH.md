# An isolated mathematical orchestrator for MossDL

**Decision for Sol.** Prototype a pure allocation function inside the engine. Start with an exact marginal-benefit allocator across admitted jobs and a small size/setup rule within each job. Give the latter a bounded opportunity to challenge a bad prediction. Keep the Bayesian controller in the lab as a comparison. Across 216 confirmation traces it gained no measurable mean advantage over the simpler rule. The most valuable complexity in this experiment was recognizing when the throughput model was wrong.

[Runnable experiment](orchestrator_lab.py) · [Engine audit and prerequisites](DOWNLOAD_ENGINE_PLAN.md)

## Engine integration

EngineService defaults to `shadow`. Each participating transfer records its allocation and the inputs for offline replay while its workers execute the fixed policy. Set `TRANSFER_RANGE_PLANNER=adaptive` in the environment before launching the engine to apply the proposals. Use `TRANSFER_RANGE_PLANNER=static` for the fixed policy with planner observations disabled. A direct sidecar download request accepts an optional `planner_mode` and otherwise uses fixed scheduling.

Adaptive mode starts with up to two workers and listens for stable 500 ms samples. Large transfers can test up to four, subject to the caller's lower per-file cap, session budget and per-origin/route budget. If four harm throughput or yield little gain, the controller can test the smaller width once. It keeps the smaller width when the measurement improves goodput by 10%, or when a smaller allocation stays within 3% of the measured rate at the larger width. Disk pressure, a rate limit, an origin refusal, cross-origin probe redirects, lack of strong identity, and another job on the same scope all constrain exploration. Accepted reductions keep the bytes workers already handed to the writer. Remaining bytes return to the range queue.

The sidecar holds a primary permit through probe and completion. Additional permits are leased under the same lock as budget validation and returned when workers exit. A lower target must persist for a tick before workers retire, except following a refusal. The production budget covers adaptive Rust jobs in one sidecar, and the existing Python engine continues to admit provider/account work and enforce fallback policy. Rates for concurrent jobs can interact even under legal socket counts. Planner predictions and measured completion remain distinct observations.

You can replay any `details.allocator` object from a `range_allocation` event inside a separate sidecar process. Use `details.job_index` to select the recorded job's width from the response. Snapshot rates are bytes/second and contain no origins or credentials. For example, with the release binary built:

```powershell
'{"jsonrpc":"2.0","id":1,"method":"range_plan_replay","params":{"version":1,"budget":3,"scope_caps":[3],"demands":[{"remaining":10485760,"priority":0,"ceiling":4,"flow_rate":1048576,"shared_rate":null,"scope":0}]}}' | & .\src-tauri\target\release\transfer-core.exe
```

The response includes `"widths":[3]`. The planner's production decision function evaluates the snapshot without issuing a network request. [Planner](../src-tauri/src/bin/transfer_core/planner.rs) · [Budget](../src-tauri/src/bin/transfer_core/range_budget.rs) · [Range execution](../src-tauri/src/bin/transfer_core/ranges.rs) · [Integration tests](../tests/integration/test_rust_orchestrator.py)

### Local sidecar measurements

I ran three trials per policy on each 48 MiB loopback fixture using the release sidecar. Each trial used a fresh fixture origin, injected 40 ms of response latency, ran through the Python Rust backend and checked the final SHA-256. Times include core verification and publication. The paired runner alternates policy order. [Runner](../scratch/range-planner-compare.py)

| Fixture | Fixed 1 | Fixed 2 | Fixed 4 | Adaptive, maximum 4 |
| --- | ---: | ---: | ---: | ---: |
| 8 MiB/s per response | 6.374 s | 3.275 s | 1.701 s | 1.965 s |
| 8 MiB/s shared | 6.457 s | 6.118 s | 6.118 s | 6.177 s |
| Per-response rate collapses at three or more workers | 6.340 s | 3.268 s | 8.231 s | 4.192 s |

On overload, the adaptive policy recovered 49% of fixed four's elapsed time. A fixed two with prior knowledge finished another 924 ms earlier. Adaptive finished about 264 ms behind fixed four as it sampled and increased width in the per-response case. It made six requests on the shared-cap fixture versus two for fixed two, with nearly the same completion time. These cold-origin costs support default shadow operation. The fixtures use server pacing and response delay. Calibrating against real RTT, TLS, slower destinations and mixed sustained loads remains a deployment gate.

## What “optimal” means here

There are two different decisions. At a scheduling boundary, how should an available pool of sockets be divided among jobs? Over a single transfer, when does changing its socket count repay the cost of opening connections? The first has an exact solution under useful assumptions. The second is an online prediction problem. Two origins can send the first extent at the same speed and behave differently when a second connection opens. An online policy cannot always choose the faster action without spending time observing it.

### Allocate a pool of permits

Let job i have remaining size Rᵢ in MiB, positive priority weight wᵢ, measured per-flow rate fᵢ and a shared rate ceiling cᵢ in MiB/s. With k sockets its modeled rate is gᵢ(k) = min(k fᵢ, cᵢ). For one planning snapshot minimize

    J(k) = Σᵢ wᵢ Rᵢ / gᵢ(kᵢ)
    subject to 1 ≤ kᵢ ≤ Kᵢ and Σᵢ kᵢ ≤ B.

Here B is the number of usable permits and the jobs have already been admitted, so B must cover their minima. J measures weighted predicted drain time if the allocation is held fixed. Actual queue completion times also depend on arrivals and permit recycling. Before the ceiling, the derivative of one term is −wᵢRᵢ/(fᵢk²), and its second derivative is positive. Equating marginal returns gives the continuous guide kᵢ ∝ √(wᵢRᵢ/fᵢ), clipped to limits and saturation. For integer sockets, use the exact saving

    Δᵢ(k) = wᵢ Rᵢ [1/gᵢ(k) − 1/gᵢ(k+1)].

Give the next permit to the largest positive saving. Each job's sequence of savings is nonincreasing, so any chosen smaller saving can be exchanged for a larger eligible one. Repeating this exchange gives the optimum. A heap costs O((B−jobs) log jobs) after initialization. In **300** seeded cases with two to four jobs, this rule matched exhaustive enumeration every time. Equal allocation cost **11.63% more on average** under this objective.

Scope matters here. The proof assumes separable rates and nested, diminishing gains. Two jobs sharing one host, disk or account can violate separability. Group them under their common budget before applying the rule, then test the resulting approximation against joint enumeration for small groups. If four connections slow the origin, learn that curve and restrict the admissible counts. Priority weights alone do not guarantee service under overload. Admission, aging and a service floor stay explicit.

### Choose a count as a transfer progresses

The experiment divides a file into 4 MiB useful extents. At each boundary choose 1, 2 or 4 workers. If p were open previously and a are selected, opening costs s × max(0,a−p) seconds. The measured body rate for that action is gₜ(a). With N extents, the exact all-knowing reference is the backward recurrence

    Vₙ(p) = 0 at the terminal boundary
    Vₜ(p) = minₐ [ s max(0,a−p) + 4/gₜ(a) + Vₜ₊₁(a) ].

Start with p=0. The code checks this dynamic program against exhaustive action sequences on six short traces. The oracle knows future rates for every action. Each competing policy sees only the rate obtained from its own action, after deciding. The simulator assumes known size, known effective setup cost, identical useful extent boundaries and free downshifts. Concurrent handshakes can make real effective setup much cheaper. TCP state, in-flight waste, disk queues and refusals require real engine measurements.

A simple rule follows from the break-even equation for S MiB remaining. Prefer b over a when S(1/g(a)−1/g(b)) exceeds the incremental opening time. The tested size rule uses two workers when S ≤ 128s and four otherwise, with 128 in MiB/s and s in seconds per additional permit. For example at 80 ms the cutoff is 10.24 MiB. The coefficient was selected from 64, 128 and 256 on development data. It is a lab parameter, not an appropriate universal host default.

The Bayesian alternative carries probabilities for four possible rate curves. After observing y at count a, it multiplies each weight by exp(−½[ln(y/g(a))/0.20]²), normalizes, then mixes in 4% prior weight for drift. It compares the expected elapsed time of actions over one to three decision levels. Each predicted observation updates the belief before evaluating the next action. At a leaf it prices holding a fixed action through completion. This approximates a partially observed controller. Its prior, model support and quadrature constrain what it can learn.

## Experiment and results

Run from the repository root using a standard Python interpreter. The lab uses deterministic random seeds and has no network, database or engine dependency.

    python benchmark/orchestrator_lab.py

The six families cover per-flow caps, shared caps, an intermediate saturation point, one mid-transfer change, an out-of-bank curve and short jobs. Setup is 20, 80 or 250 ms per new socket. Most cases comprise 6, 12 or 24 extents and short cases comprise 1–3. Rates have a common per-case scale and per-extent jitter, shared across policies for paired comparisons. Earlier real loopback measurements motivate the capped-origin families. Absolute simulated times do not predict WAN performance.

The development set contained 36 cases. It selected the size/setup rule on average relative completion gap. An exploratory comparison used 108 additional cases. Then four finalists were compared on 216 cases with a fresh seed. Each case contributes equally. A 4% gap means completion took 1.04 times that case's exact reference time.

| Policy on 216 confirmation cases | Mean gap | p95 gap | Mean sockets opened per transfer |
| --- | ---: | ---: | ---: |
| Always four | 6.42% | 26.78% | 4.00 |
| Size/setup cutoff | **4.34%** | 21.95% | **3.60** |
| Two-level Bayesian lookahead | 4.35% | **20.80%** | 3.68 |
| Three-level Bayesian lookahead | 4.35% | 20.80% | 3.68 |

The paired mean difference, size rule minus two-level Bayesian, was −0.01 percentage points. A 1,000-resample case bootstrap spanned −0.50 to +0.47 points. This describes this trace distribution only. The third lookahead level increased median decision time from roughly 0.05 to 0.54 ms in Python on this machine, with identical rounded scores. Ordinary-case evidence favors implementing the simpler decision first.

**Where the models broke.** On a 48 MiB job with useful rates of 8, 16 and 6 MiB/s for one, two and four workers respectively, the size rule and Bayesian policies all took **8.32 s**. The exact optimum took **3.16 s** with two. Every original model assumed adding sockets could only increase speed or leave it unchanged. More computation preserved the bad assumption.

A targeted challenger provisionally halves four workers once if observed rate falls below 80% of the lowest predicted four-worker rate. It keeps two if useful rate increases by over 10%. In the same case it took **3.74 s**. Across 100 stationary stress cases varying the four-worker rate from 4 to 15 MiB/s, average excess over the oracle fell from **83.51% to 41.07%**. On another 150 ordinary cases, the cutoff and challenger both averaged **3.97%** excess, rounded. The remaining 41% gap matters. A harmful rate still inside the predicted envelope often never triggers a trial. This challenger was designed after observing a failure and is an experimental guard. Real capacity changes during an A/B window can also masquerade as a worker-count effect.

## How Sol should integrate it

1. **Isolate the decision logic.** Build a pure Rust planner module beside the existing range scheduler. Its only inputs are a versioned observation snapshot, prior planner state and a monotonic timestamp. Return a proposed action, expiry, predicted gain, uncertainty, reason and next planner state. Keep file handles, networking, credentials, timers and database access in the existing engine. Offline replay can run the same function in a separate process. In production a pure module avoids an RPC per decision. [Core scheduler](../src-tauri/src/bin/transfer_core/scheduler.rs) · [Engine policies](../engine/limits.py)
2. **Enforce feasibility outside the model.** The engine owns admission, host/account/route limits, byte and writer budgets, range eligibility, pause/cancel, Retry-After and disjoint reserved extents. Validate proposal generation and expiry against current state before execution. Reject stale or infeasible actions with structured telemetry. If the planner times out, fails numerically, lacks evidence or is disabled, keep the current legal allocation. Use one allocator per budget so two controllers cannot independently spend the same spare permit.
3. **Collect comparable observations.** For each origin/route/policy scope accumulate useful unique bytes per active second, effective startup overlap, discarded bytes, writer-held time, throttling, and connect-to-first-byte. Use distinct estimates for payload time and durable drain. Suppress network exploration under disk hold, user cap or server cooldown. For a cold origin start with the current conservative policy. For unknown size use bounded observations instead of substituting an arbitrary remaining length into the cutoff.
4. **Shadow the allocator and cutoff.** Replay recorded inputs, enumerate tiny feasible cases, and test deterministic decisions, conservation, cancellation, aged jobs and nonpositive gains. For splitting an owned extent of R MiB, with old/new speeds v,u and new-worker startup L, equal predicted finish yields x = v(R+uL)/(v+u) for the original worker. A split can help only if R>vL. Round within legal boundaries and reprice discard cost and uncertainty. Log a counterfactual estimate as a prediction. Actual alternative outcomes require matched experiments.
5. **Test a bounded challenger on real fixtures.** Compare fixed 1/2/4, the cutoff, the allocator plus cutoff, and the challenger as separate arms. Include global cap, per-connection cap, overload at four, slow disk, noisy traffic, host-policy ceilings, interleaved large/small jobs and one mid-job capacity reversal. For a challenge, change one count within a legal window and collect matched before/after useful throughput. Allow a trial only when expected remaining time savings can repay setup, discarded bytes and exploration cost. Charge exploratory permits to a per-origin budget, stop immediately on refusal and log why a challenge was skipped. Estimate thresholds in training fixtures and freeze before confirmation.
6. **Decide with the product objective.** Report first usable file, package makespan, weighted job completion, oldest eligible wait, p95 control lag, extra requests/bytes and CPU per planner decision. Run paired SHA-verified real transfers with one engine build switching policy, and include cold/warm and direct/tunneled cohorts. Use the earlier audit's performance gates and a static rollback. Require demonstrated improvement over the size rule and ordinary-case nonregression before enabling Bayesian lookahead. If shared bottlenecks dominate, spend the next experiment on joint resource prices or a small constrained allocation search. If identification dominates, improve the challenger before extending its horizon.

**What the experiment establishes.** The cross-job allocator is exact for the stated snapshot objective. A two-level Bayesian predictor and a size rule tied on mean synthetic single-job completion. Challenging an invalid rate model helped substantially in one class of failures. The best fleet-wide orchestrator still depends on measured MossDL workloads, competing resource constraints and which completion times users value.
