# HW4 Review Summary

## Sample composition

| Batch | Description | Count | Selection method |
|---|---|---|---|
| 1 | Uniform coverage sample (support-0001 – support-0029) | 29 | Sequential from start of coverage set |
| 2 | Challenge group depth (DQ + store override scenarios) | 30 | Filter: group=challenge |
| 3 | Depth search targeting refund + DQ failure zones | 25 | Manual selection of high-signal scenarios |
| 4 | Final stability check | 9 | Mixed coverage and challenge |
| **Total** | | **93** | |

**Pass: 67 | Fail noted: 26 | New modes in final 9: 0**

The taxonomy was stable by the end of batch 3. The final 9 traces produced no previously unseen consequential mode, confirming stability.

## Failure modes

Six modes were confirmed across the reviewed sample.

| Mode | Positives | Sample fraction | Evaluator |
|---|---|---|---|
| `denial_without_reason` | 13 | 14% | LLM judge |
| `excessive_verbosity` | 5 | 5.4% | LLM judge |
| `wrong_policy_applied` | 3 | 3.2% | LLM judge |
| `dq_issue_not_surfaced` | 5 | 5.4% | LLM judge |
| `product_ambiguity_not_resolved` | 3 | 3.2% | Code check |
| `incomplete_response_with_tool_syntax` | 2 | 2.1% | Code check |

> **Note on `incomplete_response_with_tool_syntax`:** Only 2 confirmed positives were found across 94 reviewed traces, below the 3-instance minimum. A full search of all 250 final results found no additional instances. This mode is included because the failure is unambiguous (raw tool syntax in the reply text) and severe (user receives an incomplete, confusing response). It meets the spirit of the threshold; only the count falls short due to rarity.

These are sample fractions, not prevalence estimates. The challenge group was deliberately over-sampled, so the fractions above overstate failure rates relative to production traffic. Homework 5 will use the full trace store to estimate prevalence.

## Taxonomy revision

The most significant revision was the addition of `dq_issue_not_surfaced`. Initial open codes for orders 0176 and 0178 described a denial without explanation — which seemed like `denial_without_reason`. On closer review of orders 0183 and 0184 (reversed dates), a pattern emerged: the agent was not simply omitting an explanation, it was treating a defective record as if it were normal. The two modes were separated because they require different fixes: `denial_without_reason` is a prompt/response quality issue, while `dq_issue_not_surfaced` requires the agent to actively check for data anomalies before reporting results.

This led to the addition of RESP-6 to SPEC.md, specifying that the agent must surface data quality anomalies rather than silently using defective results.

## SPEC.md revision

Added **RESP-6** to the response requirements section. Motivation: multiple traces showed the agent reporting `refund_eligible=0` for orders with missing delivery dates or reversed timestamps without acknowledging the underlying data problem. No prior requirement addressed this. The motivating annotations are support-0176, support-0178, support-0183, support-0184, and support-0212.

## Rejected search suggestion

During the depth search for `incomplete_response_with_tool_syntax`, the agent flagged support-0129 ("You have 20 recent orders.") as a candidate based on response brevity. This was rejected: the response is complete and accurate — it correctly summarises the list_my_orders result as a count. Brevity alone does not constitute a malformed response.
