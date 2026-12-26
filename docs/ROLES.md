# Roles

A role lets a person do certain things in one place: a journal, a division, or the whole group. A role in a bigger place counts in everything inside it, so the editor of a division edits all its journals. Without a role the answer is no.

What each role allows is written in code, so nobody can widen a role by hand. Who holds which role is stored in the database, with who granted it, when it starts, when it ends and who ended it. Nothing is deleted.

This is separate from what visitors may see. That rule is `Model.objects.public()`, see [DIVISIONS.md](DIVISIONS.md). A signed-in person who may do more is a question for `can()`. Do not mix the two.

## Grant, change and end a role

Open the admin, then **Accounts, Role grants**. You need a staff account. You see and change only the roles of places you control.

| To | Do this |
| --- | --- |
| Grant a role | Press **Add**. Give the email address of the account, the role and the place. An end date is a good idea for guest editors. |
| See everyone at a journal | Open **Journals** and press **People** in its row, or filter the list by place. |
| See everything one person can do | Search for the email address, or open the account. |
| Limit a role to fewer journals | Open the grant and choose the journals under **Narrow to**. The wide role ends and the person gets the same role in each journal you chose. |
| End a role | Tick it in the list and choose **End the selected roles now**. It stops with the person's next click. |

The rules, which the admin checks for you:

- You grant roles only for a place you control.
- A role that can itself grant roles comes from one level higher, and for the whole group from a superuser. An editor-in-chief appoints handling editors and reviewers. The manager of the division, or a publishing administrator, also appoints editors-in-chief and production editors.
- Who appoints editors can open papers through a friend. Give the administrator role to people you trust with that. Every grant is in the audit log.
- Nobody grants or extends their own role, not even a superuser. You may end your own.
- The group's own workspace roles (project manager, finance and so on) are always for the whole group and need the right to manage users. Nobody gives a workspace role with a right they do not have themselves.
- Every change is in the audit log: `role.granted`, `role.dates_changed`, `role.ended`.
- When a journal or division is deleted, its grants end.
- Ending someone's role does not end the roles they granted to others. Look at the list of the journal when a chief or manager leaves.

A person with separate accounts for the publishing portal and the workspace needs the role on the account they use for that work.

## Roles and actions

| Role | Granted for | Allows |
| --- | --- | --- |
| Handling editor `publishing-editor` | journal, division, group | `open_paper`, `handle_paper` |
| Editor-in-chief `publishing-editor-in-chief` | journal, division, group | `open_paper`, `handle_paper`, `resolve_appeal`, `accept_without_reviews`, `grant_editors`, `issue_certificates` |
| Production editor `publishing-production-editor` | journal, division, group | `open_paper`, `produce_paper` |
| Journal reviewer `publishing-reviewer` | journal, division, group | `review_papers` |
| Publishing administrator `publishing-administrator` | journal, division, group | `view_reports`, `view_fees`, `manage_fees`, `grant_editors`, `grant_roles`, `issue_certificates` |
| Division manager `division-manager` | division, group | `accounts.grant_roles`, `payments.propose_fees`, `view_reports`, `grant_editors`, `grant_roles` |
| Service roles: coordinator, finance officer, project member, client owner, client reviewer | division, project, client | See [SERVICES.md](SERVICES.md). A division manager also has the service actions listed there |
| AI roles: model engineer, model tester, research lead, clinical signer | division | See [AI_RELEASES.md](AI_RELEASES.md). A division manager also has the actions listed there. The research lead and the division manager also have `ai_cloud.open_contract`, `propose_contract` and `approve_contract` |
| Annotation roles: annotator, checker, clinician | annotation | See [ANNOTATION.md](ANNOTATION.md). The division manager chooses the team, and a coordinator runs the projects |

| Action | Means |
| --- | --- |
| `ai_cloud.open_contract` | See which client may call which AI release, and the list of its calls. Shows no input and no answer |
| `ai_cloud.propose_contract` | Propose a contract, take a proposal back or refuse it, and end a contract |
| `ai_cloud.approve_contract` | Approve a contract that another person proposed |
| `publishing.open_paper` | Read a paper with its files, reports and reviews |
| `publishing.handle_paper` | Checks, reviewers, integrity cases and the decision |
| `publishing.resolve_appeal` | Decide an appeal against a rejection |
| `publishing.accept_without_reviews` | Accept a paper with fewer reviews than the journal asks for, with a written reason |
| `publishing.produce_paper` | Typeset, send the proof, publish, register the DOI. Only once the paper is accepted |
| `publishing.view_fees` | See the invoices of a paper |
| `publishing.manage_fees` | Issue, waive and refund invoices |
| `publishing.view_reports` | See the totals of a journal. They name no paper |
| `publishing.review_papers` | Belong to the reviewers of a journal. Opens no paper |
| `publishing.grant_editors` | Appoint handling editors and reviewers, and change the settings of a journal, also whether reviewers get [reading help](READING_HELP.md) |
| `publishing.grant_roles` | Appoint editors-in-chief, production editors and administrators |
| `publishing.issue_certificates` | Thank the reviewers of a journal with a certificate, and revoke one, see [CERTIFICATES.md](CERTIFICATES.md) |
| `accounts.grant_roles` | Appoint the manager of a division |
| `payments.propose_fees` | Propose the fees of a journal or programme. Another person from finance approves them, see [FEES.md](FEES.md) |

These rules beat every role:

- Nobody handles, produces or bills a paper they wrote, not even a superuser. They keep what an author sees.
- Being listed as an author is a conflict at once, also when the address is not confirmed yet. It opens the paper only for an account with that confirmed address.
- Someone listed by mistake signs in with that address and says so, from the paper or from the link in the email. The paper closes for them. The conflict stays until an editor-in-chief who is not on the paper agrees, on the editorial page of that paper. If every editor-in-chief is listed, give someone else the role. The person who submitted the paper or uploaded a version cannot say this.
- Nobody handles a paper they agreed to review or have reviewed. An invitation alone changes nothing. Before the decision their other roles do not count on it either, so names and fees stay hidden.
- Someone who handles a paper as an editor does not see its fees before the decision, whatever other roles they have.
- A reviewer reads a paper while their review is open. It closes when they finish or decline, and when the decision is made. They do not read the other reviews.
- Only the assigned reviewer opens the reading help for a review. Editors and authors do not learn from any page or log that it was used, except when the reviewer says so in the review, see [READING_HELP.md](READING_HELP.md).
- Editors do not see drafts, nor papers whose submission fee is still open.
- An appeal is decided once, and not by the editor who rejected the paper.
- Nobody issues or revokes their own certificate as a reviewer. Who wrote a paper that a journal decided in a year sees no reviewers and no certificates of that journal and year. Another chief or an administrator does it.
- The audit log and the finance pages follow these rules too: an author does not see who reviews their paper, and an editor who also has a finance role sees no fees of papers they still work on.

A superuser can do everything else. Opening a paper only because of that is recorded as `superuser.opened`. A refusal is recorded as `permission.denied.<action>`. The staff switch only lets a person sign in to the admin. It opens no papers and no fees.

## Protect a new page

For one record:

```python
@login_required(login_url=LOGIN_URL)
def paper_notes_view(request, manuscript_number):
    paper = get_object_or_404(Manuscript, manuscript_number=manuscript_number)
    enforce_paper(request, HANDLE_PAPER, paper, 'You are not an editor of the journal this paper belongs to.')
```

For a list:

```python
@require_action(HANDLE_PAPER, login_url=LOGIN_URL, message='This page is for editors.')
def paper_list_view(request):
    papers = allowed(request.user, HANDLE_PAPER, Manuscript.objects.all())
```

- `can(person, action, record)` asks about one record, `allowed(person, action, queryset)` about a list. Both use the same rule in the database.
- `can(person, action)` without a record asks about the whole group. `can_anywhere(person, action)` is for menus and for list pages, and says nothing about a record.
- Fetch a record from the form or the address with `get_object_or_404(allowed(...), pk=...)`.
- In the admin, use `ScopedRecordAdmin` from `accounts/scoped_admin.py`. Staff read there what their roles cover, and only a superuser changes it, because the rules and the history are in the portal pages.
- A page that shows audit events uses `events_visible_to(person)` from `accounts/audit.py`.
- `role_holders(action, record)` gives the people to notify. For papers use `editors_to_tell(paper)`, which leaves out the authors.

Then add the address to `publishing/tests_roles.py`. The test walks all addresses and fails until you do.

A new model that belongs to a paper needs a line in `publishing/access_rules.py`. A model without one raises an error, so it cannot be open by accident.

## Add a kind of place, an action or a role

An app describes its own in a module that its `AppConfig.ready` calls. `accounts` never imports it.

```python
register_place('journal', label='Journal', model=Journal, parent='division', parent_path='division')
register_subject(Manuscript, place='journal', path='journal', limits=..., own=...)
register_actions('publishing', {'publishing.open_paper': 'Read a paper.'})
register_role('publishing-editor', name='Handling editor', description='...', places=('journal', 'division', GROUP),
              actions=('publishing.open_paper',), grant_action='publishing.grant_roles')
```

`limits` returns the records on which no role counts. `own` returns those open for another reason than a role, such as being the author. A person's roles are read once for each request, so a page costs one query for them and one for each question about a record.

Internships still use the helpers in `internships/permissions.py`.

## Who changes what a role opens

- People give only roles that open nothing more than they have themselves (`accounts/role_rules.py`).
- Only a superuser makes, changes or deletes a workspace role or a Django group. Other staff can look at them.
- Only the super administrator restores backups. The admin refuses this right for every other role.

## The release

Before the release, with the new code in place and before `migrate`:

```
python manage.py check_role_move
```

It changes nothing. It lists who gets which role, and who could open every paper and no longer can.

`migrate` then gives a role in every existing journal to everybody who had a publishing flag, so nobody who edits today is locked out:

| Before | After |
| --- | --- |
| Editor-in-chief flag | Editor-in-chief in every journal |
| Editor flag, or a workspace role that manages research | Handling editor in every journal |
| Publisher flag, or a workspace role that approves documents | Production editor in every journal |
| Reviewer flag | Journal reviewer in every journal |
| A workspace role that manages users | Publishing administrator for the whole group. No longer opens papers |
| Only the staff switch | Nothing |

The owner then does this, once:

1. Run `python manage.py check_role_move` again and grant a role to anyone in the second list who still needs one.
2. Run `python manage.py list_roles` and end or narrow what is too wide. Start with editors who work for one journal.
3. Give each division a manager, or keep granting roles as superuser.
4. Grant roles for every journal that is created later. A new journal has no editors until someone does.
5. Tell co-authors that they must confirm their email address to open a paper someone else submitted.

Workspace roles and publishing are separate from now on. Someone who later gets a workspace role that manages users, research or documents does not get into publishing with it. Grant the publishing role as well.

The old flags stay in the database for one release and are not read. Going back one release therefore works, but a role ended after the release would come back with the old flag. The record of ended roles stays.
