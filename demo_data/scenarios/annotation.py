"""
A sample labelling project of the Agriculture division, with work in every state.

Every picture is drawn here by code: leaves with spots, whose places are known, so the sample people can answer
right or wrong on purpose. Every name says "Sample". The scenario calls the same step functions as the pages, so
every rule counts here as well. It takes the client through the normal way: a request from the public form, an
invitation, and a colleague whom the client adds.
"""

from __future__ import annotations

import io
import random
import uuid
from datetime import timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from PIL import Image, ImageDraw

from demo_data.accounts import DemoAccount
from demo_data.runner import ScenarioClient

ANNOTATION_ACCOUNTS = [
    DemoAccount("label_manager", "label.manager", "Sample Label Manager", "Labelling", "Division manager, Agriculture"),
    DemoAccount("label_coordinator", "label.coordinator", "Sample Label Coordinator", "Labelling", "Coordinator, Agriculture"),
    DemoAccount("label_checker", "label.checker", "Sample Checker", "Labelling", "Checker of the labels"),
    DemoAccount("annotator_one", "annotator.one", "Sample Annotator One", "Labelling", "Annotator, has an item on the screen"),
    DemoAccount("annotator_two", "annotator.two", "Sample Annotator Two", "Labelling", "Annotator, at work"),
    DemoAccount("annotator_failed", "annotator.three", "Sample Annotator Three", "Labelling", "Annotator, did not pass the test"),
    DemoAccount("annotator_new", "annotator.four", "Sample Annotator Four", "Labelling", "Annotator, has not started"),
    DemoAccount("farm_owner", "farm.owner", "Sample Farm Owner", "Labelling", "Client owner", invited=True),
    DemoAccount("farm_reviewer", "farm.reviewer", "Sample Farm Reviewer", "Labelling", "Client reviewer", invited=True),
]

PROJECT = "Sample: spots on maize leaves"
CLIENT = "Sample Farm Cooperative"
SAFEGUARD_NAME = "Sample Label Coordinator"
RUST, YELLOW, HOLE = "Rust spot", "Yellow patch", "Hole"
COLOURS = {RUST: "#A8430A", YELLOW: "#FFE27A", HOLE: "#102D43"}
GUIDE = (
    "Sample guide, for trying out the pages only.\n\n"
    "Draw one box around every rust spot and every yellow patch. The box touches the edge of the spot.\n\n"
    "Leave out the soil and the line in the middle of the leaf. A leaf without spots gets no box."
)
WIDTH, HEIGHT = 900, 600


# ------------------------------------------------------------------------------ the pictures


def draw_leaf(number: int) -> tuple[bytes, list[dict]]:
    """A made-up leaf on made-up soil, and the boxes that a careful person would draw. The same number, the same leaf."""
    chance = random.Random(number)
    image = Image.new("RGB", (WIDTH, HEIGHT), (122, 92, 62))
    draw = ImageDraw.Draw(image)
    for _ in range(260):  # Crumbs of soil.
        x, y, size = chance.randrange(WIDTH), chance.randrange(HEIGHT), chance.randrange(2, 9)
        draw.ellipse((x, y, x + size, y + size), fill=chance.choice([(104, 77, 50), (140, 108, 76)]))
    green = (chance.randrange(62, 92), chance.randrange(128, 156), chance.randrange(48, 74))
    draw.ellipse((40, 110, WIDTH - 40, HEIGHT - 110), fill=green)
    draw.line((40, HEIGHT // 2, WIDTH - 40, HEIGHT // 2), fill=(178, 204, 138), width=7)
    for x in range(120, WIDTH - 90, 70):
        draw.line((x, HEIGHT // 2, x + 46, 190), fill=(120, 168, 92), width=2)
        draw.line((x, HEIGHT // 2, x + 46, HEIGHT - 190), fill=(120, 168, 92), width=2)
    truth = []
    # Each spot has a field of its own, so two never touch.
    fields = [(x, y) for x in (190, 330, 470, 610) for y in (185, 320)]
    for x, y in chance.sample(fields, chance.choice([0, 1, 2, 2, 3, 3, 4]) if number % 7 else 0):
        name = chance.choice([RUST, RUST, YELLOW])
        w, h = chance.randrange(40, 96), chance.randrange(36, 80)
        x, y = x + chance.randrange(12), y + chance.randrange(12)
        draw.ellipse((x, y, x + w, y + h), fill=(166, 74, 22) if name == RUST else (226, 206, 84))
        if name == RUST:
            draw.ellipse((x + w * 0.3, y + h * 0.3, x + w * 0.7, y + h * 0.7), fill=(112, 44, 12))
        truth.append({"label": name, "x": x, "y": y, "w": w, "h": h})
    draw.text((14, HEIGHT - 22), f"Sample picture {number}, drawn by a program", fill=(235, 225, 210))
    return _png(image), truth


def _png(image) -> bytes:
    written = io.BytesIO()
    image.save(written, format="PNG")
    return written.getvalue()


def _name(number: int) -> str:
    return f"sample-leaf-{number:02d}.png"


# ------------------------------------------------------------------------------ the client


def _invited(user, ctx):
    """Open the link of the invitation and choose a password, as the person would."""
    page = reverse("accounts:accept_invitation", kwargs={"token": user.invitation_token})
    ScenarioClient().post(page, {"password1": ctx.password, "password2": ctx.password})
    user.refresh_from_db()
    ctx.expect(user.check_password(ctx.password), f"{user.email} could not accept the invitation.")
    from accounts.email_verification import mark_verified

    mark_verified(user)
    return user


def _ask_from_outside(offering, contact):
    from services import requests

    record, _is_new = requests.send_request(
        offering, submission_key=uuid.uuid4(),
        details={
            "contact_name": contact.full_name, "contact_email": contact.email, "organization_name": CLIENT,
            "country": "Kenya", "what_they_have": "Sample request: drawn pictures of leaves.",
            "how_much": "About 40 pictures", "needed_by": timezone.localdate() + timedelta(days=40),
            "says_personal_data": "no", "answers": [],
        },
    )
    return record


def _client_project(ctx, u):
    """From the first request to an accepted quote. Returns the client project."""
    from accounts.models import User
    from accounts.role_services import grant_role
    from divisions.models import Division
    from services import colleagues, quotes, requests
    from services.access_rules import COORDINATOR
    from services.models import ServiceOffering

    manager, coordinator = u["label_manager"], u["label_coordinator"]
    division = Division.objects.get(slug="agriculture")
    ctx.expect(
        division.status == Division.Status.LIVE,
        "The Agriculture division is not live, so nobody can send it a request. Make it live and run this again.",
    )
    for person, role in ((manager, "division-manager"), (coordinator, COORDINATOR)):
        grant_role(person, role, division, note="Demo data.")
        person._live_grants = None
    offering = ServiceOffering.objects.create(
        division=division, slug="sample-leaf-labelling", name="Sample: labelling of leaf pictures",
        summary="A made-up service for trying out the pages. We mark spots on drawn pictures of leaves.",
        is_active=True,
    )
    contact = next(account for account in ANNOTATION_ACCOUNTS if account.key == "farm_owner")
    record = requests.take(_ask_from_outside(offering, contact), by=coordinator)
    record = requests.save_scope(record, personal_data=False, legal_note="", by=coordinator)
    record = requests.open_client_space(record, organization_name=CLIENT, by=coordinator)
    owner = u["farm_owner"] = _invited(record.requester, ctx)

    colleague = next(account for account in ANNOTATION_ACCOUNTS if account.key == "farm_reviewer")
    colleagues.invite(record.organization, email=colleague.email, full_name=colleague.full_name, by=owner)
    u["farm_reviewer"] = _invited(User.objects.get(email=colleague.email), ctx)

    today = timezone.localdate()
    draft = quotes.save_draft(
        record,
        details={
            "currency": "USD", "terms": "Sample terms, for trying out the pages only.",
            "valid_until": today + timedelta(days=30), "payment_days": 14,
        },
        milestones=[
            {
                "title": f"Sample part {number}", "description": "Labels for a part of the sample pictures.",
                "amount": Decimal("10.00"), "due_on": today + timedelta(days=14 * number), "change_rounds": 2,
            }
            for number in (1, 2)
        ],
        by=coordinator,
    )
    quote = quotes.approve(quotes.submit(draft, by=coordinator), by=manager)
    return quotes.accept_quote(quote, full_name=owner.full_name, by=owner)


# ------------------------------------------------------------------------------ the work


class _Sample:
    """The project while it is being filled. Parts that normally run in the background are run at once."""

    def __init__(self, ctx, engagement):
        self.ctx, self.u, self.engagement = ctx, ctx.users, engagement
        self.coordinator, self.checker = self.u["label_coordinator"], self.u["label_checker"]
        self.truth: dict[str, list[dict]] = {}
        self.codes: dict[str, str] = {}
        self.project = None

    # ---- the guide

    def write_guide(self, text: str, names: list[str]):
        from annotation import guides

        labels = [{"name": name, "colour": COLOURS[name], "code": self.codes.get(name, "")} for name in names]
        return guides.send(
            guides.save_draft(self.project, text=text, labels=labels, by=self.coordinator), by=self.coordinator
        )

    def agree(self, guide) -> None:
        from annotation import guides

        owner = self.u["farm_owner"]
        guides.agree(guide, full_name=owner.full_name, by=owner)
        self.codes = dict(guide.classes.values_list("name", "code"))

    # ---- the pictures

    def upload(self, numbers) -> list:
        """The client uploads the pictures, ten at a time as on the page."""
        from services import files

        uploads = []
        for number in numbers:
            content, self.truth[_name(number)] = draw_leaf(number)
            uploads.append(SimpleUploadedFile(_name(number), content, content_type="image/png"))
        rows = []
        for start in range(0, len(uploads), files.MAX_FILES_AT_ONCE):
            rows += files.add_files(
                self.engagement.request, uploads[start:start + files.MAX_FILES_AT_ONCE], by=self.u["farm_owner"],
                from_client=True,
            )
        for row in rows:
            files.check_file(row.pk)
        return rows

    def fill(self, rows, *, tests: int = 0, hidden: int = 0):
        """A new batch with these files. The checker gives the first items their known answers."""
        from annotation import batches, content
        from annotation.models import Item

        batch = batches.create_batch(self.project, by=self.coordinator)
        batches.add_items(batch, [row.pk for row in rows], by=self.coordinator)
        for item in batch.items.all():
            content.prepare(item.pk)
        ready = list(batch.items.filter(status=Item.Status.OPEN).select_related("source").order_by("source__name"))
        for number, item in enumerate(ready[:tests + hidden]):
            batches.set_known_answer(
                item, use=Item.Use.TEST if number < tests else Item.Use.HIDDEN, answer=self.right(item),
                by=self.checker,
            )
        return batch

    def open(self, batch) -> None:
        from annotation import batches

        batches.confirm_safeguard(batch, full_name=SAFEGUARD_NAME, by=self.coordinator)
        batches.open_batch(batch, by=self.coordinator)

    # ---- the answers

    def right(self, item) -> dict:
        return {"boxes": [{**box, "label": self.codes[box["label"]]} for box in self.truth[item.source.name]]}

    def nearly(self, item) -> dict:
        """The right boxes as a careful hand draws them, one or two pixels off."""
        return {"boxes": [{**box, "x": box["x"] + 1, "w": box["w"] - 2} for box in self.right(item)["boxes"]]}

    def wrong(self, item) -> dict:
        """One box on the soil, where nothing is."""
        return {"boxes": [{"label": self.codes[RUST], "x": 4, "y": 4, "w": 60, "h": 40}]}

    def take(self, key: str):
        """What the server gives this person next, or ``None``."""
        from annotation import work
        from annotation.models import Label

        task = work.next_task(self.project, by=self.u[key])
        return Label.objects.select_related("item__source").get(pk=task.id) if task else None

    def save(self, label, key: str, answer: dict) -> None:
        from annotation import work

        work.save_label(label, answer, by=self.u[key])

    def ask(self, label, key: str) -> None:
        from annotation import work

        work.ask_checker(label, note="Sample question: is this rust, or only soil on the leaf?", by=self.u[key])

    def pass_test(self, key: str) -> None:
        from annotation.batches import MIN_TEST_ITEMS

        for _ in range(MIN_TEST_ITEMS):
            label = self.take(key)
            self.save(label, key, self.nearly(label.item))

    def label_everything(self, key: str, *, wrong: int = 0, asked: int = 0) -> None:
        """All that is left. The first ``asked`` ordinary items go to the checker, the next ``wrong`` are wrong."""
        while label := self.take(key):
            if label.known:
                self.save(label, key, self.nearly(label.item))
            elif asked:
                asked -= 1
                self.ask(label, key)
            elif wrong:
                wrong -= 1
                self.save(label, key, self.wrong(label.item))
            else:
                self.save(label, key, self.nearly(label.item))

    def settle_everything(self) -> None:
        from annotation import checking

        for item in checking.queue(self.project, by=self.checker).select_related("source", "project"):
            checking.settle(item, self.right(item), by=self.checker)

    # ---- the result

    def deliver(self, file_format: str, note: str):
        from annotation import results

        result = results.ask_for(
            self.project, file_format=file_format, ends_on=timezone.localdate() + timedelta(days=60),
            by=self.coordinator,
        )
        results.make(result.pk)
        result.refresh_from_db()
        self.ctx.expect(result.status == "ready", f"The sample result was not made: {result.problem}")
        return results.deliver(
            self.project, [result], self.engagement.milestones.get(position=1), note=note, by=self.coordinator
        )


def seed(ctx):
    from annotation import batches, guides, projects, quality
    from annotation.access_rules import ANNOTATOR, CHECKER
    from services import projects as client_projects

    u = ctx.users
    engagement = _client_project(ctx, u)
    sample = _Sample(ctx, engagement)
    sample.project = projects.create_project(engagement, name=PROJECT, kind="boxes", by=sample.coordinator)
    for key, role in (
        ("label_checker", CHECKER), ("annotator_one", ANNOTATOR), ("annotator_two", ANNOTATOR),
        ("annotator_failed", ANNOTATOR), ("annotator_new", ANNOTATOR),
    ):
        projects.add_member(sample.project, u[key].email, role, by=u["label_manager"])
        u[key]._live_grants = None

    # The client sends the first version back and agrees to the second one.
    first = sample.write_guide("Sample guide: mark the spots.", [RUST, YELLOW])
    guides.ask_for_changes(first, note="Sample answer: please say what to leave out.", by=u["farm_owner"])
    sample.agree(sample.write_guide(GUIDE, [RUST, YELLOW]))

    # Batch 1 is finished. One question and one disagreement went to the checker.
    batch = sample.fill(sample.upload(range(1, 17)), tests=5, hidden=1)
    sample.open(batch)
    for _ in range(5):
        label = sample.take("annotator_failed")
        sample.save(label, "annotator_failed", sample.wrong(label.item))
    sample.pass_test("annotator_one")
    sample.pass_test("annotator_two")
    sample.label_everything("annotator_one", asked=1)
    sample.label_everything("annotator_two", wrong=1)
    sample.settle_everything()
    batch.refresh_from_db()
    ctx.expect(batch.status == "done", "The first sample batch is not finished.")
    quality.measure(batch)

    # The client sends the first delivery back and gets a second one.
    delivery = sample.deliver("csv", "Sample delivery: the labels as a table.")
    client_projects.ask_for_changes(delivery, note="Sample request: please send it as COCO.", by=u["farm_owner"])
    sample.deliver("coco", "Sample delivery: the same labels as COCO.")

    # Batch 2 is open, with items in every state.
    rows = sample.upload(range(17, 35))
    rows += _unusable(sample)
    batch = sample.fill(rows, hidden=1)
    sample.open(batch)
    mine = set()
    while len(mine) < 5:
        label = sample.take("annotator_one")
        if label.known:
            sample.save(label, "annotator_one", sample.nearly(label.item))
        elif len(mine) < 4:
            mine.add(label.item_id)
            sample.save(label, "annotator_one", sample.nearly(label.item))
        else:
            mine.add(label.item_id)
            sample.ask(label, "annotator_one")
    met = 0
    while met < 4:  # Three times the same answer, and once another one.
        label = sample.take("annotator_two")
        met += label.item_id in mine
        different = label.item_id in mine and met == 4
        sample.save(label, "annotator_two", sample.wrong(label.item) if different else sample.nearly(label.item))
    held = sample.take("annotator_one")  # Stays on the screen of the first annotator.
    unused = batch.items.filter(status="open", labels__isnull=True).exclude(pk=held.item_id).first()
    if unused is None:
        unused = batch.items.filter(status="open").exclude(pk=held.item_id).first()
    batches.withdraw_item(unused, reason="Sample reason: this leaf belongs to another field.", by=sample.coordinator)

    # Batch 3 is being prepared, and two files wait outside. The page shows what is missing.
    waiting = sample.upload(range(35, 43))
    sample.fill(waiting[:-2])

    # A new version of the guide waits for the client.
    sample.write_guide(GUIDE + "\n\nNew in this version: mark every hole as well.", [RUST, YELLOW, HOLE])

    # What the clock does otherwise: compare the hidden checks, and show the annotators their numbers.
    transaction.on_commit(quality.check_annotators)
    transaction.on_commit(quality.refresh_shown_numbers)

    states = set(sample.project.items.values_list("status", flat=True))
    ctx.expect({"open", "review", "done", "withdrawn", "refused"} <= states, f"Only these item states: {states}")
    ctx.record("Labelling", "1 sample project with 3 batches, items in every state, and 2 result files for the client")


def _unusable(sample) -> list:
    """A picture that opens elsewhere but has too many bits for each colour, so it cannot become an item."""
    from services import files

    upload = SimpleUploadedFile("sample-unusable.png", _png(Image.new("I;16", (40, 40))), content_type="image/png")
    rows = files.add_files(sample.engagement.request, [upload], by=sample.u["farm_owner"], from_client=True)
    for row in rows:
        files.check_file(row.pk)
    return rows
