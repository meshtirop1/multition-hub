# Certificates

Two kinds: for interns who finished, and for peer reviewers of a journal. Both have a number and a QR code that lead to a public page where anybody can check them.

## Interns, many at once

Open the internship portal, then **Issue many certificates**. Coordinators and administrators of internships see this page.

1. Find people by programme, department, division or completion date. At first the list shows who has no certificate yet.
2. Choose the people, the type and the template. One list has at most 200 people.
3. Look at the preview. It says who gets a certificate, who is left out and why. Nothing is issued yet.
4. Press **Issue**. The next page shows the progress and the result for each person. You can close it, the work goes on.
5. Download all PDF files as one ZIP.

A person who has a valid certificate is left out. To replace it, tick **Also give a new certificate to people who have a valid one**. The old one then stops being valid.

If something fails, the others still get theirs. Press **Try the open ones again**. Nobody gets two.

If a file cannot be added to the ZIP, the ZIP still has all the others, and `MISSING.txt` in it names the missing numbers.

### Revoked or replaced

The PDF of a revoked or replaced certificate cannot be downloaded any more, because the file itself still looks valid. The intern keeps seeing that the certificate existed, and reads the reason after signing in. The public page says that it was revoked and when, but not why.

## Reviewers

Open the publishing portal, then **Reviewer certificates**. An editor-in-chief does this for the own journal, a publishing administrator for the journals of their role. Choose the journal and the year. The preview, the progress and the ZIP work as for interns.

Only the person who started a list can try it again, because the certificates are issued in that name.

The reviewer gets an email, and finds the PDF under **My certificates**. There they also choose whether the public page shows their name. Without the name, the page still says that the certificate is valid.

### Nobody learns who reviewed which paper

- A certificate names the journal and the year. It never names a paper or a date of a review.
- Only years that are over have certificates. Those for 2026 can be issued from 1 January 2027.
- A review counts when it is complete, has no conflict of interest, and the journal has decided on the paper. The year is that of the last decision that ended the review.
- A paper that is opened again, for example after an appeal, counts nowhere until it is decided again, and then in the year of the new decision. So a year that is over can lose a paper but never gets one. A certificate issued for it later is therefore no sign of a new decision.
- Only papers that this person could have reviewed count for this person, not those they wrote or decided on. There must be at least 5 of them in the year. With fewer, this person gets no certificate for that year.
- The certificate says "at least" so many reviews, and never more than half of the papers that this person could have reviewed. Somebody who reviewed all 6 papers of a year reads "at least 3".
- A paper counts only when at least 5 reviewers of that year could have reviewed it, and at most half of them did. Otherwise its author could guess who it was. So a journal that has 3 reviews for each paper needs at least 6 reviewers.
- A certificate that replaces another one says the same number as the first one, whatever happened to the papers since. So two versions compared tell nothing.
- Without the name of the reviewer, the public page also leaves out the editor-in-chief and the day of issue, for everybody. An editor-in-chief does not stand on the own certificate, and somebody else issues it on another day, so these two lines would give the name away. The PDF always has the name of the reviewer.
- Nobody issues their own certificate. Who wrote a paper that the journal decided in that year cannot issue for that year, because the list shows the reviewers. The audit log also hides everything about the certificates of that year from this person. For everybody else it leaves out how many people a list or a ZIP had.

The limits are `MIN_PAPERS` and `MIN_REVIEWERS` in `publishing/services/reviewer_certificates.py`.

### What is left over

These rules stop a certain answer. They do not stop every guess:

- A certificate says that somebody reviewed for this journal in this year. In a small journal with 5 papers, an author who knows this can guess right in up to half of the cases.
- We know who wrote a paper and who decided on it. We do not know who else could not have reviewed it, for example a colleague of the author. Somebody who knows this can guess better.
- Somebody who collects all certificates of one journal and year, and knows the authors of all its papers, can rule out some combinations. The names on the public page help with that. A reviewer can switch off the own name.
- Who issues certificates sees the list of reviewers. When a paper is opened again between two visits, a reviewer who has no certificate yet can leave the list or get a lower number there. Issue the certificates of a year in one go, soon after it is over.
- Old papers that are moved here from the research desk keep the date of their decision. Move them before you issue certificates for those years.
- Certificates issued before these rules keep their number, also when they are replaced. A lower number on the new one would tell more.
- We cannot stop reviewers from telling somebody themselves.

### Revoke one

Open the certificate from the list and write a reason. Do not name a paper in it. The reviewer reads the reason. The public page only says that the certificate was revoked.

## The number and the public page

| For | Number | Page |
| --- | --- | --- |
| Interns | `MHT-CERT-...` | `/internships/verify/` |
| Reviewers | `MHT-REV-...` | `/publishing/verify/` |

A number typed on the wrong page leads to the right one. Both pages share one limit of 60 checks in 5 minutes for each internet address, also for people who signed in, and every check is logged. The numbers are random and too long to guess. Older numbers of interns are shorter, such as `MHT-CERT-2025-A1B2C3`. They stay valid.

## When somebody asks for their data

An export has the certificates of both kinds. When an account is erased, the name goes from the certificates of a reviewer, and they can no longer be downloaded. The certificate of an intern is kept, as proof of the internship.

## For developers

The shared parts are in `multition/certificates/`: the drawing, the work on a list, the ZIP and the check of a number. Each person of a list is one task and one transaction. The files of interns are stored. Those of reviewers are drawn when somebody asks, from what was saved on the day of issue.
