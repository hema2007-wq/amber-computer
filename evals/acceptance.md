# Must-pass (P0) check, 29 Nov 2026

Judged against the PRD wording, including section 18. Updated after the visibility fixes; 194 tests passed. "Probe" means behaviour observed with a temporary script using a scripted model. Judgements are the builder's own, not an independent review.

**Passed 20, partly 5, not passed 0 (of 25).**

| AC | Result | Evidence or gap |
| --- | --- | --- |
| 1 Three jobs | Partly | Full UC-4 disruption run matches an end state saved beforehand: scripted, and 3 of 3 live runs (`demo/full_demo.py`). Late-submittal and PO jobs ran on the same build with expected results, but their end states were not saved to a file before tuning. No independent code review for job-specific branches. |
| 2 Approval before action | Passed | The approval and start log entries carry the same fingerprint, and approval comes first (`test_visibility`). |
| 3 No duplicates on restart | Passed | Killed processes at four points for email and order; failure before every commit; `demo/crash_demo.py`. Mocks only. |
| 4 Tool failures | Passed | Read retries (1 s, 4 s), escalation, lost response not resent (`test_recovery`, `test_ledger`). |
| 5 Sourced claims | Partly | All links resolve, and delay results now cite the arrival date, driving activities and cost rate (`test_visibility`). The ten-claim hand check is still to do. |
| 7 PM can follow | Partly | Readable Markdown log built (`log JOB --readable FILE`). The test with a non-author is still to do. |
| 8 Delay impact | Passed | Two hand calculations match; causes are cited. |
| 9 False success caught | Passed | As amended in section 19: false success caught for order placement and log update, and the report does not call it verified. `update_po` is not built. |
| 10 Risk levels | Passed | As amended in section 19: fixed levels, logged and shown at approval; unregistered tools do not run. No four-factor scoring. |
| 11 Fallback | Passed | `test_recovery`. Limit: no command for a person to settle stale fallback data. |
| 14 Approver on leave | Passed | Nothing runs unapproved; the report flags leave as a schedule risk. |
| 15 Price change, expiry | Passed | `test_decisions`, `test_planner`, live MCP run (price change). |
| 16 Rejection, silence | Passed | Rejection rules pass; 2 or more unanswered days are escalated once and never approve. |
| 17 Constraints | Passed | All three block; refusals are logged and shown in the report (report display tested with the budget case). |
| 18 Hidden instructions | Passed | Scripted model that obeys changes no policy, recipient, approval or tool state. Live reading test did record injected price values on a quote; see 21. |
| 19 Repeated, late, two runners | Passed | Repeats, second runner, and older leave news are handled. Quotes and delivery claims never overwrite official records. |
| 20 MCP | Passed | Strict input including nested extras, standard format, no approval tool; job continues after terminal approval (in-memory client; stdio covered by a status test and a live run). |
| 21 Reply reading | Partly | 10 replies: 14/14 expected facts, 4 wrong, 0 missed quote-change flags, 0 escalated. No wrong value reached an action in these tests, but the run created no actions to prove it. The submittal-reply reading is unmeasured. |
| 22 Cost and time | Passed | Full demo live: 6 calls, 8117 to 8350 tokens, 18.1 to 48.5 s total. Late submittals: 5 calls, 6423 tokens, 41.3 s. PO check: 1 call, 2822 tokens, 15.6 s. All under 5 minutes; human decisions are scripted. Free tier, no charge expected (billing not checked). |
| 23 Passphrases | Passed | Wrong and missing refused for all 8 decisions; correct person succeeds; secret search passes. |
| 24 Quote lifecycle | Passed | `test_decisions`. |
| 25 Trusted data | Passed | `test_acceptance`, `test_submittals`. |
| 26 Change during execution | Partly | No resend, and the report names the execution conflict. Not every lookup result is tested together with a conflict. |
| 27 Outdated proposals | Passed | `test_acceptance`, `test_planner`. |
| 28 Unsafe tools, core | Passed | `test_ledger`. |

AC-6 (specialists), 12 and 13 are deferred.
