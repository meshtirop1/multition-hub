# Services

Paid work for clients, from the first request to the last invoice. The code is in `services/`. The annotation app will use it for its projects and does not need its own quotes, invoices or client pages.

## Add a service

Open the workspace, then **Service Requests, Services we sell**, and press **Add a service**. You need to be the manager of the division or a group administrator.

| Field | Means |
| --- | --- |
| Division | Where it shows. It cannot be changed later |
| Name, address, short text | What visitors read. The address is the last part of the link |
| What the client must tell us | One question on each line. End a line with `(optional)` if the answer may stay empty |
| Reply time in days | Shown to visitors as a promise, and late requests are marked. Leave it empty to promise nothing |
| Order | Lower numbers come first |
| Active | Only active services can be seen and requested |

A service shows on the public site when three things are true: it is active, its division is live and the services module of the division is switched on. Until a division has one, its site keeps the texts and the contact form it had before.

A service is never deleted once somebody asked for it. Switch it off instead.

## The steps

| Step | Who | What happens |
| --- | --- | --- |
| 1. Request | A visitor, or a client owner who is signed in | The form at `/<division>/services/<service>/`. No files and no private data |
| 2. Scope | Coordinator or division manager | Takes the request, asks questions, notes whether personal data is involved, opens the client space |
| 3. Quote | Coordinator or manager writes it, somebody else approves it | Milestones with prices, terms and the last day to accept. Approval sends it to the client |
| 4. Agreement | Client owner | Accepts online with their full name. The price and the terms are copied into the project |
| 5. Deliver | The team | Hands over a milestone with a note and files |
| 6. Accept | Client owner | Accepts, or asks for changes as often as the quote allows |
| 7. Invoice | The system | Makes the invoice for the accepted milestone. The client pays online, or finance records a bank payment |

A project is finished when all its milestones are accepted.

### States

Each record moves only along these lines. `services/states.py` holds the chart, and everything else is refused.

| Record | From, to |
| --- | --- |
| Request | new, scoping, quoted, agreed. A quote that ends brings it back to scoping. Until it is agreed it can be declined by us or withdrawn by the client |
| Quote | draft, review, sent, accepted. Review can go back to draft. A sent quote can be declined, expired, replaced or withdrawn |
| Project | active, then completed or cancelled. Both end the roles of the team; the client can still read deliveries and invoices |
| Milestone | planned, delivered, accepted. A delivered one can go to changes and is then delivered again. Cancelled with the project |
| Invoice | issued, then paid, waived or void. A paid one can be refunded |

- A quote is changed only as a draft. To change a sent quote, write a new version. The old one stays open until the new one is approved, and is then closed.
- A quote is refused after its last day, even before the nightly task marks it as expired.
- Two clicks at the same moment cannot do a step twice. Each step locks the request first and then changes the status in one statement that names the status it must have.
- Every step is in the audit log as `services.<step>`, and every refusal as `permission.denied.<action>`.

## Who may do what

| Role | Granted for | May |
| --- | --- | --- |
| Division manager `division-manager` | division, group | Everything a coordinator may, approve quotes, manage the services, grant coordinators and project members |
| Service coordinator `service-coordinator` | division | Take and decline requests, write quotes, run projects, see money |
| Finance officer for services `service-finance` | division, group | Approve quotes, see money, record bank payments, cancel invoices. No messages, no files, no contact details |
| Project member `project-member` | one project | Deliver, write messages, share files. No prices |
| Client owner `client-owner` | one client | Ask for work, accept quotes and deliveries, pay, write messages, share files, add and remove reviewers |
| Client reviewer `client-reviewer` | one client | Read the projects, write messages, share files. No prices |

- Nobody approves a quote they wrote or submitted, not even a superuser. Everybody who changed the draft counts as a writer.
- Somebody who belongs to a client has no staff rights over the work of that client.
- Being a superuser never opens the client pages. Only a client role does.
- Finance officers and further client owners are appointed by a superuser in the admin under **Accounts, Role grants**. The first client owner is appointed when a coordinator opens the client space.
- An owner adds and removes the reviewers of their own client on the page **Colleagues**: at most 25 people, and 10 invitations an hour. Accounts of staff and of the other portals are refused, without a reason. The last owner cannot give up the role.
- Project members are added on the page of the request.
- A record of somebody else answers "not found", and the attempt is recorded.

To protect a new page, start with `find(request, actions, queryset, pk=...)` from `services/access_rules.py`. To protect a new step, decorate it with `step` and call `need(by, action, record)` first. Then add the address to `AddressTests` in `services/tests_pages.py`.

## Files

- Nothing can be uploaded before the quote is accepted.
- When the project holds personal data, nothing can be uploaded until a signed data agreement is recorded, nor after it ends. This counts for both sides.
- Files are checked by type, size (25 MB) and content, stored encrypted and scanned for malware. Nobody can open a file before the scan says it is clean. A file with malware is deleted at once.
- `files.read_file` is the only way to the content. It asks for permission and writes the audit log. Files are always downloaded, never shown inside a page.

The scanner is ClamAV. Set `MALWARE_SCANNER_HOST` and `MALWARE_SCANNER_PORT`, and let the web server and the scanner (`StreamMaxLength`) accept 26 MB. Without a scanner uploads stay closed in production, and everything else works. In development files are accepted and marked as not scanned.

## Money

- Invoices use the shared code in `payments/`: discount codes, currency rates, Paystack, the ledger and the nightly check for lost payments. Payment references begin with `SRV-PAY-`.
- An invoice has one line for the milestone and one for a discount. The lines always add up to the total.
- A full discount marks the invoice as waived.
- A payment that does not match the invoice settles nothing. The client reads on the page and in an email that it arrived and that they must not pay again, and online payment of this invoice is closed. Finance is told, and the ledger lists the invoice under "Needs staff verification". It opens again when Paystack reports that all of it was refunded. Otherwise finance records the payment by hand, or cancels the invoice and makes a new one.
- A client who opened the payment page before using a discount code pays the old price. The invoice is paid, and finance is told about the difference.
- A second payment, or one for a cancelled invoice, is reported to finance and never lost.
- The group ledger is for people with a workspace role for finance, and shows all divisions. A role in a division does not open it. Nobody sees the invoices of a client they act for there, or of work they asked for.
- Refunds are started at Paystack. When Paystack confirms a full refund the invoice changes to refunded.
- The code adds no tax.

## Emails

Each step tells the other side by email after it is saved. An email names the reference and links to the page. It never holds messages, file names, prices or answers.

## How annotation plugs in

An annotation project belongs to one `Engagement`, which already has the client, the team, the milestones, the data agreement and the files.

1. It points to it: `engagement = models.ForeignKey('services.Engagement', on_delete=models.PROTECT)`.
2. It is a place of its own inside the place `project`, with its own roles and rules in `annotation/access_rules.py`. When a project is completed or cancelled, the roles inside it end as well.
3. It asks `files.why_closed(engagement)` before it takes any data in, and reads files in the background with `files.read_for_task`.
4. It hands over a result with `projects.deliver(milestone, note=..., by=...)`. The file itself stays in annotation, with its own last day. Accepting it and the invoice follow by themselves.
5. It registers its links with `links.register_links` when it starts. The page of a project shows them under "Work in this project", to staff and to the client. A builder gives only links that this person may open.

`services` must never import the annotation app. How annotation itself works is in [ANNOTATION.md](ANNOTATION.md).

## Try it out

`python manage.py seed_demo` makes two services, one client and requests at different steps. All of them say "Sample". It runs only in development. It also makes a sample labelling project, see [ANNOTATION.md](ANNOTATION.md#try-it-out).
