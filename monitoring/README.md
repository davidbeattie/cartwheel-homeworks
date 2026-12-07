# Monitoring — denial_without_reason

## Two-period comparison

| Period | Corrected rate | 95% CI | Raw rate | n random |
|--------|---------------|--------|----------|----------|
| before | 0.1543 | [0.000, 0.457] | 0.20 | 10 |
| after  | 0.2600 | [0.000, 0.587] | 0.30 | 10 |

Judge: `denial_without_reason-v4` (gemma4:31b via Ollama cloud).
Agent model: `gemma4:31b`. Both periods use the same 50 monitoring scenarios.

## Questions

### 1. Did the corrected failure estimate move between the two periods?

Yes. The corrected estimate rose from 0.154 in the before period to 0.260 in the after period, and the raw flag rate moved from 0.20 to 0.30. Both values exceed the 0.15 threshold.

### 2. Do the intervals support a conclusion, or is the result uncertain?

The result is uncertain. Both 95% confidence intervals include zero and span more than 0.5 of the range, reflecting the small random sample size (10 traces per period). The apparent increase from before to after cannot be distinguished from sampling noise at this sample size. A larger random sample or more periods would be needed to conclude that quality genuinely declined.

### 3. What did the risk groups reveal that the random estimate did not?

The `policy_lookup` risk group selected 6 conversations per period (those involving `get_policy` or `search_help_center`). Inspecting the flagged risk traces directly shows whether policy-lookup conversations fail more often than the overall population — this gives a targeted set of traces for error analysis without relying on the population estimate. The random estimate cannot isolate this subgroup.

### 4. What action should happen if the estimate crosses the threshold?

Pull the traces flagged by `denial_without_reason_verdict = 1` from Langfuse. Manually review a sample to confirm whether the failure mode is genuinely present or whether the judge is flagging borderline cases. Confirmed failures become new evaluation cases in the Homework 6 CI suite (as regression cases if the agent should reliably avoid them, or capability cases if the behaviour is intermittent). This closes the loop from monitoring back to the eval suite.
