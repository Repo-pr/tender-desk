# Demo video — 2m30s script

Read this as a voice-over while recording the console. Each section is
timed; the right-hand column tells you what to be on screen for.

Tone: calm, specific, understated. Do not sell. Let the numbers do it.

---

## 0:00 – 0:20   The problem                                (screen: Overview)

> "Every public tender in India comes with eligibility rules. A registered
> contractor still has to read fifty pages per notice to find out if they
> can even bid. Tools exist that automate the reading. What nobody has
> solved is the trust problem — automation that can say, with evidence,
> how often it is wrong."

## 0:20 – 0:35   What this is                              (screen: Overview)

> "Tender Desk reads a notice, rules it against one bidder's credentials,
> and queues anything it refuses to decide. Each decision the reviewer
> makes becomes a rule it can apply next time — but only inside the
> scope that reviewer approved. The claim is on screen. Automation rising
> while audit disagreement stays flat means the rules are sound."

## 0:35 – 1:00   The loop                        (screen: click Run next batch)

> "Each notice is read by Gemini, structured into clauses, and ruled
> against the bidder. The feed shows every decision as it lands. Most
> are arithmetic — turnover floors, registration classes, certificates.
> Forty percent settle automatically on batch one. The rest go to the
> reviewer."

## 1:00 – 1:30   The human loop                    (screen: Queue, open a case)

> "Here is a case the system refused. The clause is pulled out verbatim,
> with the URL it came from and the time it was read. The quote is
> checked against the source document — anything the model cites that
> cannot be found there is discarded. The reviewer calls it. Eligible,
> not eligible, and one line on why."

## 1:30 – 1:55   The rule, bounded                 (screen: Approve the draft)

> "That sentence becomes a rule, in English, scoped to the case that
> taught it. Before approval, the regression harness replays every
> tender the system has already decided against the ledger-with-this-
> rule-added. If any case would flip from not-eligible to eligible, the
> approval is refused. A dangerous override is still possible, and
> logged. Everything else goes into the ledger with the reviewer's name."

## 1:55 – 2:15   The curve                       (screen: Run batch 2, 3, 4)

> "Rule in force, batch two runs. Eighty percent automated. The guard
> refused rules fifteen times — stopping them at their own boundary.
> Batch three, ninety-three. Batch four, one hundred. The control for
> the same corpus with learning disabled rises only to forty-seven, so
> the climb is attributable to the rules, not to easier tenders."

## 2:15 – 2:30   The audit                                      (screen: Audit)

> "Final check. Ten automatically-settled cases, drawn with a seed fixed
> before the run. The reviewer re-decides them, blind. The system's
> answers stay hidden until every one is called. Two disagreements —
> both false approvals. We traced the cause of each, shipped the fix,
> and wrote tests that would have caught them. Measured, not claimed."

---

## Final still                                 (screen: results.json download)

End on the results JSON downloading. One beat of silence.

---

## Recording notes

- **Dry-run the console first**, with `python -m console --ledger demo.json`
  and a pre-built `answers.json` if recording fast.
- Keep your cursor still between actions. Movement off-topic reads as
  flailing on video.
- If Gemini is slow during recording, pause the voice-over — do not
  narrate the loading. One beat of silence is better than "it's thinking".
- Export at 1080p, unlisted YouTube. The submission form accepts YouTube,
  Loom, or Google Drive with link-sharing on.

## Words to avoid

- "amazing", "beautiful", "clean" — tells not shows
- "basically" — anything you say after this word is wrong
- "just" — minimises your work
- "powered by", "leveraging", "unlock" — vendor-pitch register
