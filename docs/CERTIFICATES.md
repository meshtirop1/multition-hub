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

## Reviewers

Open the publishing portal, then **Reviewer certificates**. An editor-in-chief does this for the own journal, a publishing administrator for the journals of their role. Choose the journal and the year. The preview, the progress and the ZIP work as for interns.

The reviewer gets an email, and finds the PDF under **My certificates**. There they also choose whether the public page shows their name. Without the name, the page still says that the certificate is valid.

### Nobody learns who reviewed which paper

- A certificate names the journal and the year. It never names a paper or a date of a review.
- Only years that are over have certificates. Those for 2026 can be issued from 1 January 2027.
- A review counts when it is complete, has no conflict of interest, and the journal has decided on the paper. The year is that of the decision.
- A journal needs at least 5 decided papers with reviews and 5 reviewers in a year. With fewer, nobody gets a certificate for that year.
- The certificate says "at least" so many reviews, and never more than half of the papers of that year. Somebody who reviewed all 6 papers of a year reads "at least 3".
- Nobody issues their own certificate. Who wrote a paper that the journal decided in that year cannot issue for that year, because the list shows the reviewers.

The limits are `MIN_PAPERS` and `MIN_REVIEWERS` in `publishing/services/reviewer_certificates.py`.

### Revoke one

Open the certificate from the list and write a reason. Do not name a paper in it. The reviewer reads the reason. The public page only says that the certificate was revoked.

## The number and the public page

| For | Number | Page |
| --- | --- | --- |
| Interns | `MHT-CERT-...` | `/internships/verify/` |
| Reviewers | `MHT-REV-...` | `/publishing/verify/` |

A number typed on the wrong page leads to the right one. Both pages share one limit of 60 checks in 5 minutes for each visitor, and every check is logged. The number of a reviewer is random and too long to guess.

## When somebody asks for their data

An export has the certificates of both kinds. When an account is erased, the name goes from the certificates of a reviewer, and they can no longer be downloaded. The certificate of an intern is kept, as proof of the internship.

## For developers

The shared parts are in `multition/certificates/`: the drawing, the work on a list, the ZIP and the check of a number. Each person of a list is one task and one transaction. The files of interns are stored. Those of reviewers are drawn when somebody asks, from what was saved on the day of issue.
