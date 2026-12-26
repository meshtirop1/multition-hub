# Fees

This page is about two kinds of fee: applying for an internship, and sending or publishing a paper in a journal. Research fees and partner invoices work as before.

The amount comes from a fee rule. It is charged at one fixed moment, copied into the record, and never changes with the rules later. What waits for a fee does not move on until the fee is settled.

## Set a fee

Open **Workspace, Finance, Fees**.

1. One person proposes an amount for a programme, a single position or a journal, with a reason. Finance proposes everywhere. The manager of a division proposes for the journals and programmes of that division.
2. Another person from finance approves it. Nobody approves their own proposal, not even a superuser, and the database refuses it too.
3. The rule counts from its start, or from the approval when that is later. It closes the rule it replaces at that moment. A rule with an end only takes over for that time: afterwards the older rule counts again.

A rule is never edited or deleted. Close it with a reason and propose a new one. One person may close a rule, because closing never sets a new amount.

An amount of 0 is a rule too: the fee is free, and that is written down for each paper or application.

### When there is no approved rule

| Fee | What happens |
| --- | --- |
| Internship application | A position uses its own rule, then the rule of its programme, then the amount stored on the position. That amount is USD 10.00 for a new position, as before. |
| Sending a paper | Nothing is charged. |
| Publishing an accepted paper | Nothing is charged by itself. Finance can still send an invoice by hand. |

Set the fee before you publish a position. The public pages read the same rules, so they always show the amount that is charged.

## What is charged, and when

| Fee | Charged when | Until it is settled |
| --- | --- | --- |
| Internship application | The applicant sends the application | It has the stage "Waiting for the application fee". Recruiters do not see it |
| Sending a paper | The author sends the paper | It stays with the author. No editor sees it and the automatic checks wait |
| Publishing a paper | The paper is accepted | It cannot be published. Production can prepare it |

A fee is settled when it is paid, waived, covered by a 100% discount code, or free. Settling happens in one place for each kind: `internships/services/fees.py` and `publishing/services/fees.py`, both in `after_settlement`.

One fee is charged once. A second click finds the first record. Sending a revised paper costs nothing. Applying again for the same position is covered by the fee that was already paid. When two requests arrive together, a row lock makes the second one wait, and a unique key in the database refuses a second invoice.

The page says before payment that an applicant who is not chosen, or who withdraws, does not get the fee back, and that Multition refunds it when it cancels the position.

## Who sees what

- **Recruiters** do not see an application that waits for its fee: not in lists, counts, filters, exports, messages, the admin or by its address. Such an application cannot be moved forward by any code, because the model refuses to save it.
- **Editors** do not see a paper that waits for its submission fee. When it is released it arrives as if it was sent at that moment, so nothing shows that it waited. Editors never see an amount or a payment state.
- **Reviewers** never see fees.
- **Production editors** read only: "This paper is on hold. The publishing office has to release it before it can be published." They no longer see invoices.
- **People in finance who also handle a paper as an editor** do not see its invoices before the decision: not in the ledger, the export, the list of payments that need a look or the audit log. The pages say that something is left out.

## Waivers, bank transfers and refunds

Only finance does these: on **Finance, Internship fees** for applications, and on the publishing overview for papers.

| To | You need |
| --- | --- |
| Waive a fee | A written reason. Nobody waives their own fee |
| Confirm a payment made outside Paystack | Its reference. Each reference counts once, and nobody confirms their own payment |
| Refund a fee | A written reason. Paystack payments go back through Paystack. For another payment, send the money first and record it here |

A recruiter cancels a position on its edit page, with a reason. That is final. Applicants get a message, unpaid applications are closed and owe nothing, and paid ones appear under **Refund due**. Nothing is due for someone who withdrew, was rejected or already has the internship. Finance refunds them one by one.

A rejected paper has no publication fee. An open publication invoice is cancelled when a paper is rejected, and every open invoice when it is withdrawn. If a publication fee was already paid, finance gets a refund to make or to decide about.

## When a payment is not simple

Everything here appears under **Finance, Needs a look**, and somebody closes it with a note of what was done.

| What happened | What the code does |
| --- | --- |
| The payment failed or was left open | Nothing. The fee stays open and the payer can try again |
| The same message from Paystack arrives again | Nothing changes |
| The payer started two checkouts and paid the first | It counts |
| A second payment for a paid fee | The fee stays paid. Finance refunds the second one |
| Too little, or another currency without a known rate | The fee stays open and the hold stays. Finance decides |
| Too much | The fee is paid. Finance refunds the difference |
| A payment for a fee that was waived, cancelled or withdrawn | The record does not change. Finance refunds it |
| A refund of a part | The fee still counts as paid |
| A full refund before publishing | The paper is on hold again |
| A full refund after publishing | The article stays public, because a published article is not removed for money. Finance sees the refund |
| A refund message before the payment message | The payment is not counted |
| Paystack could not finish a refund | It is listed as still due |

The older signed fee messages (`/publishing/webhooks/fees/` and `/internships/webhooks/application-fee/`) follow the same rules. A payment message must say the amount, and without it the fee stays open. A refund message must give the reference of the payment that settled the fee, and an amount below that payment is a refund of a part. In every other case the fee stays paid and finance gets a line to look at.

Fees can be priced in one currency and paid in another. The amount and currency that were paid and the exchange rate of the checkout are saved with the payment. Payments from before this release have no saved rate.

## Enough reviews before a paper is accepted

Each journal says how many reviews it needs. An editor cannot accept a paper with fewer. Asking for a revision and rejecting stay possible at any time, also without a review.

A review counts when the reviewer finished it with a recommendation and without a conflict of interest, and is neither an author of the paper nor the editor who decides. Someone who says they were listed as an author by mistake counts once an editor-in-chief agrees. Each reviewer counts once, whatever the round, so a revision does not need everybody again.

An editor-in-chief of the journal can accept with fewer reviews. That needs a reason of at least 20 characters, which is kept with the decision and in the audit log. Being a superuser is not enough, and no author of the paper can do it.

## What the release does with existing records

| Record | What happens |
| --- | --- |
| Amounts of programmes, positions and journals | Copied unchanged into approved rules marked "carried over". A position gets its own rule only when it differs from its programme. A journal gets one only for an amount above zero |
| Applications that were sent, paid or not | Stay with recruiters and move on as before. An unpaid one can still be paid |
| Draft applications | Are charged when they are sent. A fee that was already paid for a draft counts |
| Papers that were sent | Are never charged automatically, also when they are accepted later. Finance can send an invoice by hand, and that one does hold back publishing |
| Draft papers | Are treated like new papers |
| Open invoices | Stay open and can be paid. They never stop a paper, as before |

A journal with an amount above zero starts to charge by itself. Before the release its amount was only stored. Run `python manage.py check_fee_move` before the migrations to see every amount.

The migrations can be undone. Applications that wait for their fee then go to recruiters as unpaid ones, cancelled positions become archived, and cancelled invoices become waived ones.

## For developers

- `payments/fees.py` answers what something costs now. Use `attach_position_fees` and `attach_journal_fees` for lists: one query for the whole list.
- `payments/fee_rules.py` is the only place that proposes, approves and closes rules.
- `payments/settlement.py` decides what a Paystack event does to a fee.
- Everything a recruiter sees starts from `InternshipApplication.objects.received()`.
- `Manuscript.submission_held` marks a paper that waits for its submission fee.
