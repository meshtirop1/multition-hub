# Data annotation

People label the images or texts of a client, and the numbers show how good the labels are. The code is in `annotation/`. Quotes, contract, files, deliveries and invoices stay in `services/`, see [SERVICES.md](SERVICES.md).

The first part is for the owner and everybody who runs a project. From "The way of an item" on it is for people who change the code.

## In short

### Who does what

| Who | Does | Page |
| --- | --- | --- |
| Client owner | Sends the request, accepts the quote, uploads the files, agrees to the label guide, accepts the result | Partner portal, **Services** |
| Colleague of the client | Uploads files, follows the progress, downloads the result. Decides nothing | Partner portal, **Services** |
| Division manager | Approves the quote and chooses the team. Can also do everything a coordinator does | Workspace, **Label Projects** |
| Coordinator | Sets up the project, writes the guide, prepares the batches, delivers the result | Workspace, **Label Projects** |
| Annotator | Takes a short test and then labels one item after the other | Workspace, **Label Tasks**, or the internship portal |
| Checker, or a clinician for health data | Gives known answers, decides where two people differ or somebody asked | Workspace, **Label Checks** |

One person cannot do everything. Whoever knows the project from the inside, such as its manager or checker, cannot label in it.

### How to start a project

The first two steps are the same for every service, see [SERVICES.md](SERVICES.md).

1. **Request and quote.** The client sends a request on the page of the service. A coordinator takes it, opens the client space and writes a quote. The division manager approves it, and the client owner accepts it.
2. **Files.** The client uploads the files in the client space. A coordinator can do it too.
3. **Set it up.** The coordinator opens the request in **Service Requests** and chooses "Set up a labelling project". The name must not say who the client is.
4. **Guide.** The coordinator writes what to mark and what to leave out, and sends it. The client owner agrees or asks for changes. No work starts before.
5. **Team.** The division manager adds at least two annotators and one checker by their email address. They need an account first. For health data the checker is a clinician.
6. **Batch.** The coordinator makes a batch and adds files to it. The checker gives five items the right answer for the test, and one more in each batch of up to 50 items as a hidden check.
7. **Safeguard.** The coordinator looks through the items and confirms with their full name what the division asks for, for example that the name and the location of the farm are hidden.
8. **Open the batch.** The page of the batch lists what is still missing. When nothing is missing, it opens, and the annotators can start.

During the work, the page of the project shows the progress and the quality. Look at **Label Checks** every day: items wait there when two people differ or when somebody asked.

### How the client gets the result

1. When every item of a batch has a final answer, the coordinator makes a file on the page of the project: CSV for a table, COCO or YOLO for boxes. The coordinator chooses the last day for the download.
2. The coordinator delivers the file with a part of the quote. The client gets an email.
3. The client signs in, opens the project under **Services**, and presses "Download". The file is a zip with the labels and a data sheet that explains them. It holds no names of our people.
4. The client owner accepts the delivery, and the invoice is made. Or they ask for changes, as often as the quote allows.

After the last day the file is deleted. Until the project is cancelled, a coordinator can make it again.

### Try it out

`python manage.py seed_demo` makes one sample project of the Agriculture division, with pictures of leaves that a program draws. It runs only in development, and running it again adds nothing. To make only this part, add `--only annotation --skip-base`. The command lists the accounts under "Labelling".

| Sign in as | To see |
| --- | --- |
| `label.manager`, `label.coordinator` | One finished batch, one that is open and one that is being prepared. A new guide waits for the client |
| `label.checker` | Two items to decide: two answers that differ, and a question |
| `annotator.one` | An item to label. `annotator.three` did not pass the test, and `annotator.four` has not started |
| `farm.owner`, `farm.reviewer` | What a client sees: the guide to agree to, the progress and two results to download |

The addresses end in `@demo.multition.test`. The client accounts come from a request on the public form and an invitation, as for a real client, and staff pages refuse them.

## The way of an item

1. A coordinator or manager makes an annotation project for an active client project: boxes on an image, one class for an image, or one class for a text.
2. We write a label guide with the names, colours and number keys of the labels. The client owner agrees to it. A version that was sent never changes, and each label keeps the version it was made with. A version cannot leave out a label that a known answer uses. This is checked when it is sent, when a known answer is given while it waits, and once more when the client agrees. If it does not fit then, it goes back to staff.
3. Checked files of the client space become items of a batch. We store our own copy: an image is decoded and written again, so position, comments, previews and profiles are gone.
4. A checker gives some items a known answer. They become the test, or hidden checks during the work.
5. A coordinator or manager confirms the safeguard of the division with their full name, and opens the batch.
6. An annotator passes the test and then gets one item after the other. The server chooses them.
7. Two people label an item, or one, as agreed with the client. If they agree it is done. If not, or if somebody asked, a checker decides.
8. When the last item is done the batch closes and its agreement is calculated.
9. A coordinator or manager makes a file of the results and delivers it with a milestone. The client downloads it and accepts the delivery.

| Division | What somebody confirms by name |
| --- | --- |
| Health, and every other regulated division | The data was de-identified before it was uploaded |
| Agriculture | The name and the location of the farm are hidden |
| Transport | Faces and number plates are blurred |
| Tourism | No person, address or client can be recognised |
| Others | No person, address or client can be recognised |

A batch does not open without this, and adding items takes the confirmation back. It also needs an agreed guide, five test items in the project and one hidden check for each 50 items.

## Who may do what

| Role | Granted for | May |
| --- | --- | --- |
| Division manager, coordinator | division | Set up projects, guides and batches, take items out, follow the progress. Only the manager chooses the team |
| Annotator `annotator` | one annotation project | Take the test and label what the system assigns |
| Checker `annotation-checker` | one annotation project | Decide items, set known answers, pause and resume annotators |
| Clinician `annotation-clinician` | one annotation project | The same, and the only one who decides with health data |
| Client owner | the client | Agree to a guide or ask for changes, see the progress |
| Client reviewer | the client | See the guide and the progress |

- Nobody labels in a project they know from the inside: managers, coordinators, project members, finance officers, checkers, people of the client and superusers. For roles in the project itself this also counts after the role has ended.
- Being a superuser never lets somebody label or check.
- Nobody decides about an item they had themselves, and no checker looks after their own work.
- Interns label only in projects that are open to interns, only while their placement is running, and never where the client project holds personal data. A checker looks at each of their labels.
- When the client project ends, all roles in it end. The rules also close it at that moment.

**The clinician.** The division manager chooses the clinician for each project by hand, ticks a sentence that says they checked the licence, and writes their full name. We keep the sentence, the name, the account and the time in `ClinicianConfirmation`. The system cannot check a licence, so the person who confirms is responsible, and the page says so. The role alone decides nothing with health data: without a confirmation for that very project the rules refuse, wherever the role was granted.

## Stop, and close early

**Stop** holds a whole project. Nobody labels, decides or gets a picture, and no batch opens, until a coordinator or manager lets the work go on. Everything that was saved stays. Only staff read the reason. The client sees that the work is paused.

**Close early** ends one open batch. Every item without a final answer is taken out for good, our copy of it is deleted, and whoever was working on one gets the same words as for any item that ended, hidden check or not.

## What stays secret

An annotator never learns the client, the farm, the other answer, or which items are hidden checks.

- `annotation.work` gives out a `Task` and the content, nothing else. Its id belongs to the label of this person, so two people cannot find out that they had the same item by comparing addresses.
- Saving an answer to a hidden check does exactly what saving a first answer does. It is compared up to ten minutes later by a task that runs by the clock, and a pause comes from there.
- The own score and the number of accepted items change once a night, and appear after ten finished ordinary items. Hidden checks count in both like any other item.
- A question about a hidden check gets the same answer as any other question, counts towards the limit below, and stops counting when a checker decides a question that came later.
- When the time for an item runs out, the answer is refused for all items alike.
- When an item is not with a person any more, because it was taken out, the project was stopped or the time ran out, the server refuses its picture and its answer. The page asks every ten minutes and then takes the picture off the screen.
- Names, guides and texts are refused when they hold the name of the client, its contact person, the address or the reference. This finds whole names only, so somebody still has to look.
- The audit log and the export of personal data leave out what would show a check. The export says so in fixed words for each kind of record, never for a single one.

What we cannot prevent: people who sit together and compare pictures. The time a save takes can also differ by a few milliseconds, because an answer that completes an item is compared at once.

## The pages

| Address | For |
| --- | --- |
| `/workspace/labelling/` | Annotators with a workspace account: my work, the screen, the label guide, the own numbers |
| `/internships/portal/labelling/` | The same views for accounts of the internship portal, with the session of that portal. Nothing for checkers, managers or clients is served there |
| `/workspace/checking/` | Checkers and clinicians: what waits, in the order it came, both answers without names, the annotators, and the known answers of a batch that is being prepared |
| `/workspace/annotation/` | Coordinators and division managers: projects, guide, team, batches, items, quality, results |
| `/partner-portal/services/labels/<id>/` | The client: the guide to agree to or send back, the progress and the results |

- A picture or text comes only from its own view, and only to the person who holds the item at that moment. It is sent with `private, no-store` and `nosniff`, without a file name. A text is sent as `text/plain` and put on the page as plain characters.
- These pages have a stricter content security policy than the rest of the site: scripts, pictures and connections only from our own address, no inline script, no `data:` and no `blob:`. It is in `annotation/pages.py`.
- `annotation.tests_pages` compares every response for an ordinary item with the one for a hidden check. A change that makes them differ fails there.
- The pages show numbers and never amounts of money.
- The client sees counts of finished items and nothing about people, scores, agreement or checks. Items with a known answer are finished from the start, so their share is spread evenly over the progress. Otherwise the first count would tell how many there are.
- The pages of a project in `services/` link here through `services/links.py`, so `services` does not import this app.
- A new address needs a line in `annotation.tests_desk.AddressTests` or `annotation.tests_pages`. A test fails when it is missing.

**Drawing.** Mouse, pen and finger draw, move and resize. "Move the picture" scrolls a picture that was made larger. Without drawing, "Add a box" with the number fields and buttons does the same. Keys: the number of a label, N for a new box, arrows to move, Shift and arrows to resize, Delete, Escape, Ctrl and Z.

**Work that was not sent.** Every change is kept in the `sessionStorage` of the tab under the random id of the label. It is removed when the answer is saved and when the person signs out by hand. After an automatic sign-out it stays in the tab, so that somebody can sign in and go on. That is acceptable, because it holds boxes without the picture, and the screen of the next person clears it. Closing the tab removes it. Sending the same answer twice is safe, so the page can repeat it when the connection broke before the reply came.

## Questions for a checker

Somebody who is not sure sends the item to a checker, and it does not count against them. With ten questions still waiting for a checker a person has to choose an answer or wait. Otherwise somebody could look through many items without labelling any. A question counts for three days at most, so a project whose checkers are away does not stand still.

## Never a third label

An item has the places 1 and 2. A label on it takes one of them, and the database refuses a second label for the same place, a label without a place and a second label of the same person. So a third label is not possible, even with a mistake in the code. A row lock on the item makes sure that people who press "next" together do not get an error: one gets the place and the other gets another item. An item with a known answer has no places, so any number of people can label it.

A claim lasts 60 minutes. The page can ask for more, up to four hours. After that the item goes back.

## How the numbers are calculated

**Same answer.** For a class: the same label. For boxes: every box of each answer has a partner in the other. Two boxes are partners when they have the same label and their intersection over union is at least 0.5. The boxes of the first answer choose in order of size, largest first, and each takes the free box it overlaps most. When two answers agree, the final box is the average of the two.

**Agreement for classes** is Fleiss' kappa with two answers for each item. Cohen's kappa is made for two fixed people, and here the pair changes from item to item. `P` is the share of items with the same answer. `E` is what chance alone would give: the sum of the squared shares of each label in all answers. Kappa is `(P - E) / (1 - E)`. 1 is perfect, 0 is no better than chance. When only one label was ever used it cannot be calculated and stays empty.

**Agreement for boxes** is F1 over all images together: two times the number of partners, divided by the number of boxes in both answers. It stays empty when nobody drew a box.

Both use the items with two saved answers, as they were before any checker saw them. Items where somebody asked a checker, items labelled once, known answers and items taken out do not count. The share of the same answers is stored next to the score.

**The score of one answer** is 1 or 0 for a class and F1 of the boxes for an image. The test is passed when the average reaches the pass mark. Another try always uses items the person has not seen.

**A pause** follows when the average of the last ten hidden checks, and at least five, is below the pass mark.

**The own score** is the average over all finished answers with something to compare to: hidden checks, items where two people agreed, and items a checker decided. **Accepted** are the finished answers at or above the pass mark. An answer that was the only one for its item counts as accepted. Asking a checker counts for neither.

## The result

`annotation/export.py` writes the final answers of finished batches, of one batch or all. A worker makes the file, it is stored encrypted, and every download is in the audit log. It is always a zip with `data-sheet.txt`: what was labelled, how many, the guide versions, how the answers were decided, the agreement and the limits.

| Format | For | Files |
| --- | --- | --- |
| CSV | all kinds | `labels.csv`: one line for each item, or for each box. A picture without a box has one line with empty fields |
| COCO | boxes | `annotations.json` with `images`, `annotations` and `categories`. A picture without a box has no annotation |
| YOLO | boxes | `data.yaml`, one file in `labels/` for each picture with `class x-centre y-centre width height` as shares of the picture, and `images.csv` with the picture that belongs to it |

- Every item has its file name, the SHA-256 of the file the client sent, its size, `orientation`, `guide_version` and `decided`: `agreed` (two people gave the same answer), `once` (one person labelled it) or `checker`.
- An item with a known answer is `checker` like any other, because a checker gave its answer. Nothing says which items were the test or hidden checks.
- There is no name, account or score of a person in it.
- A label that was renamed has its newest name. The code stays the same.
- A cell of a CSV file that a spreadsheet would run as a formula begins with an apostrophe, see `multition/csv_cells.py`.
- Boxes are whole pixels of the picture the right way up. `orientation` is the EXIF number of the file the client sent. When it is not 1, that file has to be turned before the boxes fit.
- One file has 200 MB at most. Above that, choose one batch.

The client gets a file only after it was delivered with a milestone, which goes through `services.projects.deliver`. The manager chooses its last day. After that the file is deleted. It can be made again, also when the project is completed, but not after it was cancelled.

## Limits

JPEG and PNG with 8 bits for each colour, up to 40 million pixels. Texts in UTF-8 up to 20 000 letters, one text in each file. An image has 2000 boxes at most. DICOM-SEG and video are not part of this.

Files are chosen one by one or several at once. A zip file cannot become items. We keep our own copy of each item until its file is removed from the client space.

Boxes are whole pixels of the image the right way up. When the camera stored an image turned, `Item.source_orientation` says how, because the original of the client may still be turned.

## Open questions for the owner

Nothing in the code assumes an answer to these.

- How annotators are paid, and whether the pages may show amounts.
- How long our copies of the items are kept after a project ends. Until this is decided they stay until the file is removed from the client space.

## Upkeep

`annotation.tasks.upkeep` runs every ten minutes: it gives old claims back, compares hidden checks, deletes our copy of files that were removed from the client space and of items that were taken out, deletes results after their last day, and repeats lost tasks. A result that could not be made for a day is given up and says so. `annotation.tasks.refresh_shown_numbers` runs every night.
