# Which desk does what

There are two desks for papers. The journals take every new paper. The research desk only finishes the papers it already has.

| Work | Where |
|---|---|
| A new paper | A journal: `/publishing/portal/author/submit/`. The old address `/research/submit/` leads there. |
| A call for papers | Made on the research pages. Its papers go to the journal of the call. |
| Review, decision, production, notices of a journal paper | The journal |
| Review, decision, publishing, notices of an old paper | The research desk: `/workspace/research/submissions/`, until the paper moves |
| Fees of a journal paper | Fee rules and invoices of the journal, see [FEES.md](FEES.md) |
| Fees of an old paper | The ledger of the research desk: `/workspace/research/payments/` |
| Private link of an old author, with status and payment | The research desk, also after a move |
| `/papers/` and `/api/v1/public/papers/` | Old papers. One that moved leads to its article and shows the notice and DOI of its journal. |
| An old paper after a move | Read only on the research desk. The journal handles it. |

No page, API, admin form, call or command starts a paper on the research desk. `seed_multition --demo` and `seed_demo` still
add sample papers there, but only with `DEBUG` on. `research/tests_old_desk.py` checks all of this.

Moving is not required. Without any moved paper, every old page, address, link and payment works as before.

## Order of a release

Put the new code in place first. Then, on the server:

1. Make a backup of the database.
2. `python manage.py check_role_move` shows who gets which role and who loses access, see [ROLES.md](ROLES.md).
3. `python manage.py check_fee_move` shows which journals start to charge, see [FEES.md](FEES.md).
4. `python manage.py check_research_move` counts the old papers.
5. `python manage.py migrate`
6. Do the steps for the owner in ROLES.md, and give each open call for papers a journal.
7. Later, and only if the owner wants it: `python manage.py move_research_papers`, see
   [MOVING_RESEARCH_PAPERS.md](MOVING_RESEARCH_PAPERS.md). It changes nothing without `--apply`.

The analysis of health readings stays off after a release unless `CLINICAL_ANALYSIS_ENABLED=true` is set, see
[Pausing the analysis](CLINICAL_AI_DISTRIBUTION_AND_LICENSING.md#pausing-the-analysis).

The three checks only read. They work before `migrate` on a database that has the separate portals (`accounts 0006`).

## Rules that differ

These rules exist on both desks and do not give the same answer. They stay apart until the last old paper is finished.

| Rule | Research desk | Journal |
|---|---|---|
| Reviews before an acceptance | Always 2 | Set for each journal |
| Which review counts | The reviewer has no conflict by the rule below | The same, with the rule of the journal |
| Fewer reviews, with a reason of 20 characters | The research manager who decides | Only an editor-in-chief |
| Conflict of interest | The account or address of the main author, any address or ORCID iD in the author text, a similar name, or an account without a name | The account that sent the paper, or the address of a listed author, also an unconfirmed one |
| The publication fee is settled | No amount is due by the call or the old fee rule of today, or a payment is paid or waived | The invoice is paid or waived, or the rule on the day of the acceptance was free. Invoices from before fee rules never stop a paper |
| Who may decide | Everybody who manages research, except authors | Editors of that journal, except authors |

The length of the reason is one setting for both, in `publishing/services/review_rules.py`.

## What can go later

Nothing is deleted from the database now. These parts can go when their condition is met, after a backup:

| Part | When |
|---|---|
| Actions of the research desk, `PeerReviewAssignment` and `EditorialDecision` | Every old paper is rejected, or moved and never to be moved back |
| The two amounts on `ResearchCall`, and new amounts in `research.FeeRule` | Every old paper is published or rejected |
| `research.FeeRule` itself | Together with `PaymentTransaction`, which points to it |
| `ResearchCall.review_mode` | With the next database change. Only a filter in the admin still reads it. The journal of the call decides now |
| `PaymentTransaction` | Never before the time ends for which the owner has to keep payment records |
| `ManuscriptSubmission` and `MovedSubmission` | Only when nobody needs the old addresses, the old API entries and the private links any more |
| The site page "Submit Research Abstract" in the admin | Any time, if the owner agrees. No page shows it since `/research/submit/` leads to the journals |
