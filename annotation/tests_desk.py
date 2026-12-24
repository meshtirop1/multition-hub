"""The pages of managers and of the client, and the known answers: who gets in, what they show, and what they do."""

import re
import warnings
from datetime import timedelta
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.paginator import UnorderedObjectListWarning
from django.urls import reverse
from django.utils import timezone

from accounts.models import AuditEvent
from accounts.portals import INTERNSHIPS
from accounts.role_services import grant_role
from annotation import (
    batches,
    checking,
    checking_urls,
    client_urls,
    content,
    desk_urls,
    desk_views,
    guides,
    projects,
    quality,
    results,
    work,
)
from annotation.access_rules import CHECK, CHECK_CLINICAL, CHECKER, CLINICIAN
from annotation.models import Agreement, AnnotationProject, Annotator, Batch, ClinicianConfirmation, Item, Label, Result
from annotation.pages import PAGE_POLICY
from annotation.progress import batches_with_counts, for_client
from annotation.projects import CLINICIAN_STATEMENT
from annotation.states import StepRefused
from annotation.testing import HEALTHY, LABELS, RUST, Kind, box, boxes, picture
from annotation.tests_access import place
from annotation.tests_pages import FewerThan, PageTestCase
from annotation.tests_results import ResultTestCase
from multition.testing import grant, make_user
from security_ops.privacy import collect_personal_data
from services import files
from services import projects as client_projects
from services.models import ProjectFile
from workspace.models import Notification

SECRET = 'Leaves of the other client'


def desk(name, record=None) -> str:
    return reverse(f'annotation:{name}', args=[record.pk] if record else [])


def check(name, record) -> str:
    return reverse(f'checking:{name}', args=[record.pk])


def client(name, record) -> str:
    return reverse(f'partner_portal:service_{name}', args=[record.pk])


class AddressTests(ResultTestCase, PageTestCase):
    """Every new address with every kind of person, and every step on the work of others."""

    def setUp(self):
        super().setUp()
        project = self.finished(name=SECRET)
        self.annotation = project
        self.result = self.ask(project)
        results.deliver(
            project, [self.result], project.engagement.milestones.first(), note='x', by=self.coordinator
        )
        self.batch = self.fill(project, work=1)
        self.item = self.batch.items.get()
        # People who should get nowhere have work of their own, so the pages are open to them.
        self.intern = make_user('ines@school.example', portal=INTERNSHIPS)
        place(self.intern)
        other = self.new_project(open_to_interns=True)
        self.elsewhere = make_user('elsewhere@multition.example')  # Checks another project of the same client.
        self.join(other, self.elsewhere, role=CHECKER)
        self.join(other, self.intern)

    def addresses(self) -> dict[str, str]:
        project, batch, item = self.annotation, self.batch, self.item
        return {
            'desk projects': desk('projects'), 'desk new': reverse('annotation:new', args=[project.engagement.request_id]),
            'desk project': desk('project', project), 'desk guide': desk('guide', project),
            'desk write_guide': desk('write_guide', project), 'desk batch': desk('batch', batch),
            'desk item': desk('item', item), 'desk content': desk('content', item), 'desk result': desk('result', self.result),
            'check batch': check('batch', batch), 'check known': check('known', item),
            'check save_known': check('save_known', item),
            'client labels': client('labels', project), 'client labels_result': client('labels_result', self.result),
        }

    def test_no_address_is_forgotten(self):
        """A new page needs a line above and in the tests below."""
        names = {f'desk {pattern.name}' for pattern in desk_urls.urlpatterns}
        names |= {f'client {pattern.name.removeprefix("service_")}' for pattern in client_urls.urlpatterns}
        names |= {f'check {pattern.name}' for pattern in checking_urls.urlpatterns} - {
            'check projects', 'check project', 'check item', 'check content', 'check settle',  # In tests_pages.
        }
        self.assertEqual(set(self.addresses()), names)

    def test_who_can_open_what(self):
        both = {'manager', 'coordinator', 'superuser'}
        clients = {'owner', 'reviewer'}
        everybody = both | clients | {
            'checker', 'elsewhere', 'anna', 'cara', 'member', 'finance', 'other_manager', 'other_owner', 'intern', 'nobody',
        }
        for name, address in self.addresses().items():
            side = name.split()[0]
            allowed = {'desk': both, 'check': {'checker'}, 'client': clients}[side]
            if name == 'desk projects':
                allowed = both | {'other_manager'}
            for who in everybody:
                browser = self.browser(None if who == 'nobody' else getattr(self, who))
                send = browser.post if name == 'check save_known' else browser.get
                with self.subTest(address=name, person=who):
                    answer = send(address)
                    if who in allowed:
                        self.assertEqual(answer.status_code, 409 if name == 'check save_known' else 200)
                        if who == 'other_manager':
                            self.assertNotContains(answer, SECRET)
                    elif who in ('nobody', 'intern'):
                        self.assertEqual(answer.status_code, 302)
                        self.assertIn('/login/', answer['Location'])
                    else:
                        self.assertIn(answer.status_code, (403, 404))
                        self.assertNotIn(SECRET, answer.content.decode())

    def snapshot(self) -> dict:
        project = self.annotation
        return {
            'project': AnnotationProject.objects.filter(pk=project.pk).values().get(),
            'team': set(projects.team(project).values_list('pk', flat=True)),
            **{
                name: list(getattr(project, name).order_by('pk').values())
                for name in ('guides', 'batches', 'items', 'annotators', 'results', 'clinician_confirmations')
            },
        }

    def test_every_step_on_the_work_of_others(self):
        project, batch, item = self.annotation, self.batch, self.item
        labels = [LABELS[0] | {'code': 'rust'}, LABELS[1] | {'code': 'healthy'}]
        guide = guides.save_draft(project, text='Next.', labels=labels, by=self.coordinator)
        guides.send(guide, by=self.coordinator)
        fields = {
            'name': 'x', 'double_share': 1, 'pass_mark': 1, 'reason': 'x', 'email': self.cara.email, 'role': CHECKER,
            'agree': 'on', 'confirmed_name': 'X', 'full_name': 'X', 'note': 'x', 'file_format': 'csv',
            'ends_on': '2099-01-01', 'milestone': '1', 'results': str(self.result.pk), 'all': '1',
        }
        staff = [self.anna, self.checker, self.member, self.finance, self.other_manager, self.owner, self.other_owner]
        attempts = [
            *((desk('project', project), step, staff) for step in desk_views._project_steps(project)),
            *((desk('batch', batch), step, staff) for step in desk_views._batch_steps(project)),
            (desk('item', item), 'withdraw', staff), (desk('guide', project), 'send', staff),
            (check('batch', batch), 'drop', [self.anna, self.elsewhere, self.manager, self.owner]),
            *(
                (client('labels', project), step, [self.other_owner, self.manager, self.anna, self.superuser])
                for step in ('agree', 'ask-changes')
            ),
        ]
        before = self.snapshot()
        for address, step, people in attempts:
            for person in people:
                for target in (guide.pk, item.pk, self.result.pk, self.checker.pk):
                    with self.subTest(step=step, person=person.email):
                        answer = self.browser(person).post(address, {**fields, 'step': step, 'target': target})
                        self.assertIn(answer.status_code, (403, 404))
        # A reviewer reads the page, but only an owner decides.
        for step in ('agree', 'ask-changes'):
            answer = self.browser(self.reviewer).post(client('labels', project), {**fields, 'step': step, 'target': guide.pk})
            self.assertEqual(answer.status_code, 403)
        # A coordinator runs the project, but does not choose the team.
        for step in ('add-member', 'add-clinician', 'remove-member'):
            answer = self.browser(self.coordinator).post(
                desk('project', project), {**fields, 'step': step, 'target': self.checker.pk}
            )
            self.assertEqual(answer.status_code, 403)
        self.assertEqual(self.snapshot(), before)

    def test_a_target_of_another_project_is_not_found(self):
        other = self.new_project()
        guide = guides.save_draft(other, text='x', labels=LABELS, by=self.coordinator)
        browser = self.browser(self.manager)
        for address, step, target in (
            (desk('guide', self.annotation), 'send', guide.pk),
            (desk('project', other), 'result-again', self.result.pk),
            (check('batch', self.batch), 'drop', Item.objects.exclude(batch=self.batch).first().pk),
        ):
            person = self.browser(self.checker) if step == 'drop' else browser
            answer = person.post(address, {'step': step, 'target': target, 'ends_on': '2099-01-01'})
            self.assertEqual(answer.status_code, 404)
        guides.send(guide, by=self.coordinator)
        answer = self.browser(self.owner).post(
            client('labels', self.annotation), {'step': 'agree', 'target': guide.pk, 'agree': 'on', 'full_name': 'O'}
        )
        self.assertEqual(answer.status_code, 404, 'the own guide, but on the page of another project')

    def test_attempts_are_recorded(self):
        self.browser(self.other_owner).get(client('labels_result', self.result))
        event = AuditEvent.objects.filter(actor=self.other_owner, action__startswith='permission.denied').latest('pk')
        self.assertEqual(event.resource_id, str(self.result.pk))

    def test_every_list_has_an_order(self):
        """Without one, a row can be on two pages or on none."""
        lists = [
            (self.manager, desk('projects')), (self.manager, desk('project', self.annotation)),
            (self.manager, desk('guide', self.annotation)), (self.manager, desk('batch', self.batch)),
            (self.checker, reverse('checking:projects')), (self.checker, check('project', self.annotation)),
            (self.checker, check('batch', self.batch)), (self.owner, client('labels', self.annotation)),
        ]
        with warnings.catch_warnings():
            warnings.simplefilter('error', UnorderedObjectListWarning)
            for person, address in lists:
                with self.subTest(address=address):
                    self.assertEqual(self.browser(person).get(address).status_code, 200)

    def test_everybody_is_on_exactly_one_page(self):
        self.anna.__class__.objects.filter(pk__in=(self.anna.pk, self.ben.pk)).update(full_name='Same Name')
        people = [quality.page_for_staff(self.annotation, number, 1)[0].person_id for number in (1, 2)]
        self.assertEqual(set(people), {self.anna.pk, self.ben.pk})

    def test_the_download(self):
        for person, address in (
            (self.coordinator, desk('result', self.result)), (self.owner, client('labels_result', self.result)),
        ):
            answer = self.browser(person).get(address)
            self.assert_private(answer)
            self.assertEqual(answer['Content-Type'], 'application/zip')
            self.assertRegex(answer['Content-Disposition'], r'^attachment; filename="[A-Za-z0-9-]+\.zip"$')
            self.assertEqual(answer['X-Content-Type-Options'], 'nosniff')
            self.assertEqual(answer['Content-Security-Policy'], "default-src 'none'; sandbox")
            self.assertEqual(answer.content[:2], b'PK')
        self.assertEqual(AuditEvent.objects.filter(action='annotation.result_downloaded').count(), 2)
        Result.objects.update(ends_on=timezone.localdate() - timedelta(days=1))
        page = self.browser(self.owner).get(client('labels_result', self.result), follow=True)
        self.assertContains(page, 'not here any more')
        self.assertNotContains(page, 'labels/results/')

    def test_a_result_that_was_not_delivered_is_not_there_for_the_client(self):
        fresh = self.ask(self.annotation)
        browser = self.browser(self.owner)
        self.assertEqual(browser.get(client('labels_result', fresh)).status_code, 404)
        self.assertNotContains(browser.get(client('labels', self.annotation)), str(fresh.pk))

    def test_the_pages_are_strict_and_private(self):
        for name, address in self.addresses().items():
            if name in ('check save_known', 'desk content', 'desk result', 'client labels_result'):
                continue
            person = {'desk': self.manager, 'check': self.checker, 'client': self.owner}[name.split()[0]]
            page = self.browser(person).get(address)
            text = page.content.decode()
            with self.subTest(address=name):
                self.assert_private(page)
                if person != self.owner:
                    self.assertEqual(page['Content-Security-Policy'], PAGE_POLICY)
                for tag in re.findall(r'<script\b[^>]*>', text):
                    self.assertTrue('src="/static/' in tag or 'type="application/json"' in tag, tag)
                ids = re.findall(r'\sid="([^"]+)"', text)
                self.assertEqual(sorted(ids), sorted(set(ids)))
                for wanted in re.findall(r'<label for="([^"]+)"', text):
                    self.assertIn(wanted, ids)
                self.assertNotIn('\u2014', text)


class DeskTests(PageTestCase):
    def setUp(self):
        super().setUp()
        self.page = self.browser(self.manager)

    def do(self, address, step, **fields):
        return self.page.post(address, {'step': step, **fields})

    def guide_data(self, *rows, text='Mark every spot.', **more) -> dict:
        data = {'text': text, 'labels-TOTAL_FORMS': len(rows), 'labels-INITIAL_FORMS': 0}
        for number, row in enumerate(rows):
            data |= {f'labels-{number}-{key}': value for key, value in {'code': '', **row}.items()}
        return data | more

    def test_from_the_service_project_to_the_delivered_result(self):
        engagement = self.project()
        # 1. The page of the service project leads here, without knowing what is behind the link.
        page = self.page.get(reverse('services:request', args=[engagement.request_id]))
        new = reverse('annotation:new', args=[engagement.request_id])
        self.assertContains(page, new)
        bad = self.page.post(new, {'name': 'Client One set', 'kind': 'image_class', 'double_share': 100, 'pass_mark': 80})
        self.assertContains(bad, 'must not name the client')
        self.page.post(new, {'name': 'Leaf set', 'kind': 'image_class', 'double_share': 100, 'pass_mark': 80})
        project = AnnotationProject.objects.get(engagement=engagement)
        home = desk('project', project)
        self.assertContains(self.page.get(reverse('services:request', args=[engagement.request_id])), home)

        # 2. The guide.
        write = desk('write_guide', project)
        self.assertRedirects(
            self.page.post(write, self.guide_data(*LABELS, {'name': '', 'colour': '#222222'})), desk('guide', project)
        )
        guide = project.guides.get()
        self.assertEqual([row.name for row in guide.classes.all()], ['Rust', 'Healthy'])
        self.do(desk('guide', project), 'send', target=guide.pk)
        owner = self.browser(self.owner)
        space = client('labels', project)
        self.assertContains(owner.get(reverse('partner_portal:service_request', args=[engagement.request_id])), space)
        self.assertContains(owner.get(space), 'Mark every spot.')
        self.assertContains(owner.post(space, {'step': 'agree', 'target': guide.pk, 'full_name': 'Olive Owner'}), 'was not saved')
        owner.post(space, {'step': 'agree', 'target': guide.pk, 'full_name': 'Olive Owner', 'agree': 'on'})
        self.assertContains(self.page.get(home), 'agreed by Olive Owner')

        # 3. The team.
        for person, role in ((self.checker, 'annotation-checker'), (self.anna, 'annotator'), (self.ben, 'annotator')):
            self.do(home, 'add-member', email=person.email, role=role)
            person._live_grants = None
        self.assertContains(self.page.get(home), self.anna.email)

        # 4. A batch with files.
        self.do(home, 'new-batch')
        batch = project.batches.get()
        address = desk('batch', batch)
        for start in (0, 5):
            uploads = [SimpleUploadedFile(f'leaf-{start + n}.png', picture(start + n)) for n in range(5)]
            self.assertRedirects(self.do(address, 'upload', files=uploads), address)
        for row in ProjectFile.objects.all():
            files.check_file(row.pk)
        first = ProjectFile.objects.order_by('name').first()
        self.do(address, 'add-files', files=[str(first.pk)])
        self.assertEqual(batch.items.count(), 1)
        self.do(address, 'add-files', all='1')
        self.assertEqual(batch.items.count(), 10)
        for item in batch.items.all():
            content.prepare(item.pk)
        self.assertContains(self.page.get(address), 'The test needs 5 items')

        # 5. Known answers, on the screen of the checker.
        checker = self.browser(self.checker)
        self.assertContains(checker.get(check('project', project)), check('batch', batch))
        next_one = check('known', batch.items.order_by('pk').first())
        for number in range(6):
            page = checker.get(next_one)
            self.assertContains(page, 'data-annotate="known"')
            use = 'test' if number < 5 else 'hidden'
            reply = self.send(checker, page.context['data']['addresses']['save'], {'use': use, 'answer': RUST})
            next_one = reply.json()['next']
        self.assertContains(checker.get(check('batch', batch)), '1 in this batch, 1 needed')

        # 6. Confirm and open.
        self.assertContains(self.do(address, 'safeguard', full_name='Mary Manager'), 'was not saved')
        self.do(address, 'safeguard', full_name='Mary Manager', agree='on')
        self.assertContains(self.page.get(address), 'Open for labelling')
        self.do(address, 'open')
        batch.refresh_from_db()
        self.assertEqual((batch.status, batch.safeguard_name), ('open', 'Mary Manager'))

        # 7. The work.
        for person in (self.anna, self.ben):
            self.pass_test(project, person)
            for _ in range(4):
                self.answer(project, person, RUST)
        page = self.page.get(home)
        self.assertContains(page, '100 percent, try 1')
        self.assertContains(page, 'Make a file')
        Agreement.objects.all().delete()

        # 8. The result.
        last = (timezone.localdate() + timedelta(days=9)).isoformat()
        self.do(home, 'result', file_format='csv', batch='', ends_on=last)
        result = project.results.get()
        results.make(result.pk)
        milestone = engagement.milestones.first()
        self.assertContains(self.page.get(home), 'Deliver files with a milestone')
        self.do(home, 'deliver', milestone=milestone.pk, results=[str(result.pk)], note='The labels.')
        milestone.refresh_from_db()
        self.assertEqual(milestone.status, 'delivered')
        self.assertContains(owner.get(space), client('labels_result', result))
        self.assertEqual(owner.get(client('labels_result', result)).content[:2], b'PK')

    def test_the_guide_form(self):
        project = self.new_project()
        write = desk('write_guide', project)
        self.assertEqual(len(self.page.get(write).context['rows'].forms), 6)
        for rows, words in (
            (LABELS[:1], 'needs between 2 and 30 labels'),
            ([LABELS[0], {'name': 'Other', 'colour': LABELS[0]['colour']}], 'its own colour'),
            ([LABELS[0], {'name': 'Other', 'colour': 'red'}], 'Label 2'),
            ([LABELS[0], {'name': 'Other', 'colour': '#111111', 'code': 'not-ours'}], 'does not belong'),
        ):
            with self.subTest(words=words):
                self.assertContains(self.page.post(write, self.guide_data(*rows)), words)
        self.assertContains(self.page.post(write, self.guide_data(*LABELS, text='For Client One.')), 'must not name the client')
        self.page.post(write, self.guide_data(*LABELS))
        guides.agree(guides.send(project.guides.get(), by=self.manager), full_name='O', by=self.owner)

        # The next version begins as a copy. A renamed label keeps its code, and one can be taken out.
        page = self.page.get(write)
        self.assertEqual([form.initial['code'] for form in page.context['rows'].forms], ['rust', 'healthy', '', '', '', ''])
        rows = [
            {'name': 'Brown rust', 'colour': '#A8430A', 'code': 'rust'},
            {'name': 'Healthy', 'colour': '#3D6B1F', 'code': 'healthy', 'DELETE': 'on'},
            {'name': 'Mould', 'colour': '#111111'},
        ]
        self.page.post(write, self.guide_data(*rows))
        self.assertEqual(
            list(project.guides.get(status='draft').classes.values_list('code', 'name')),
            [('rust', 'Brown rust'), ('mould', 'Mould')],
        )
        rows[0]['name'] = ''
        self.assertContains(self.page.post(write, self.guide_data(*rows)), 'or take the label out')

    def test_only_files_that_can_be_labelled(self):
        for kind, wrong in ((Kind.IMAGE_CLASS, 'notes.txt'), (Kind.TEXT_CLASS, 'leaf.png')):
            batch = batches.create_batch(self.new_project(kind), by=self.manager)
            address = desk('batch', batch)
            answer = self.do(address, 'upload', files=[SimpleUploadedFile(wrong, b'x')])
            self.assertContains(answer, 'Only these types')
            # The checks of the client space see the content, not only the name.
            answer = self.do(address, 'upload', files=[SimpleUploadedFile('leaf.png' if kind != Kind.TEXT_CLASS else 'x.txt', b'\x00\x01')])
            self.assertContains(answer, 'does not match')
        self.assertFalse(ProjectFile.objects.exists())

    def test_files_that_were_not_checked_or_are_of_others(self):
        project, other = self.new_project(), self.new_project()
        batch = batches.create_batch(project, by=self.manager)
        waiting = files.add_files(
            project.engagement.request, [SimpleUploadedFile('new.png', picture(1))], by=self.owner, from_client=True
        )[0]
        foreign = self.upload(other.engagement)[0]
        self.assertNotContains(self.page.get(desk('batch', batch)), 'new.png')
        for chosen in ([str(waiting.pk)], [str(foreign.pk)], ['x'], []):
            self.do(desk('batch', batch), 'add-files', files=chosen)
        self.assertFalse(batch.items.exists())

    def test_stop_and_go_on(self):
        project = self.running(items=2)
        home = desk('project', project)
        label = self.claim_work(project, self.anna)
        self.assertContains(self.do(home, 'stop', reason=''), 'was not saved')
        self.do(home, 'stop', reason='The client asked us to wait')
        self.assertContains(self.page.get(home), 'The client asked us to wait')
        project.refresh_from_db()
        for step in (
            lambda: work.next_task(project, by=self.ben), lambda: work.save_label(label, RUST, by=self.anna),
            lambda: work.read_content(label, by=self.anna),
            lambda: projects.stop(project, reason='x', by=self.manager),
        ):
            with self.assertRaises(StepRefused):
                step()
        # Neither side reads the reason.
        for person, address in ((self.anna, reverse('labelling:screen', args=[project.pk])), (self.owner, client('labels', project))):
            self.assertNotContains(self.browser(person).get(address), 'asked us to wait')
        batch = self.fill(project, work=1, hidden=1)
        batches.confirm_safeguard(batch, full_name='x', by=self.manager)
        self.assertIn('The work on this project is stopped.', batches.why_not_open(batch))
        Notification.objects.all().delete()
        self.do(home, 'go-on')
        project.refresh_from_db()
        self.assertEqual((project.stopped_at, project.stop_reason), (None, ''))
        self.assertEqual(
            set(Notification.objects.values_list('recipient__email', flat=True)), {self.anna.email, self.ben.email}
        )
        work.save_label(label, RUST, by=self.anna)

    def test_nobody_decides_while_the_work_is_stopped(self):
        project = self.running(items=1)
        self.answer(project, self.anna, RUST)
        self.answer(project, self.ben, HEALTHY)
        projects.stop(project, reason='x', by=self.coordinator)
        item = checking.queue(project, by=self.checker).get()
        with self.assertRaises(StepRefused):
            checking.settle(item, RUST, by=self.checker)

    def test_taking_an_item_out(self):
        project = self.running(items=2)
        item = project.items.filter(use='work').first()
        self.assertEqual(self.page.get(desk('content', item))['Content-Type'], 'image/png')
        self.assertContains(self.do(desk('item', item), 'withdraw', reason=''), 'was not saved')
        self.do(desk('item', item), 'withdraw', reason='A child can be seen')
        self.assertContains(self.page.get(desk('item', item)), 'A child can be seen')
        self.assertEqual(self.page.get(desk('content', item)).status_code, 409)
        self.assertNotContains(self.browser(self.owner).get(client('labels', project)), 'child')

    def test_a_text_is_shown_as_plain_characters(self):
        project = self.new_project(Kind.TEXT_CLASS)
        batch = batches.create_batch(project, by=self.manager)
        row = files.add_files(
            project.engagement.request, [SimpleUploadedFile('a.txt', b'<script>x()</script> Rust.')], by=self.owner,
            from_client=True,
        )[0]
        files.check_file(row.pk)
        batches.add_items(batch, [row.pk], by=self.manager)
        content.prepare(batch.items.get().pk)
        page = self.page.get(desk('item', batch.items.get()))
        self.assertContains(page, '&lt;script&gt;x()')
        self.assertNotContains(page, '<script>x()')

    def test_a_closed_project_can_be_read_but_not_changed(self):
        project = self.running(items=1)
        client_projects.cancel_project(project.engagement, reason='x', by=self.manager)
        batch = project.batches.get()
        for address in (desk('project', project), desk('guide', project), desk('batch', batch), desk('item', batch.items.first())):
            page = self.page.get(address)
            self.assertEqual(page.status_code, 200)
            self.assertNotContains(page, 'name="step"')
        self.do(desk('project', project), 'new-batch')
        self.assertEqual(project.batches.count(), 1)

    def test_the_search(self):
        self.new_project(name='Leaf set'), self.new_project(name='Coffee beans')
        page = self.page.get(desk('projects'), {'q': 'coffee'})
        self.assertEqual([row.name for row in page.context['page_obj']], ['Coffee beans'])
        self.assertEqual(self.page.get(desk('projects'), {'q': '"><b>&x='}).status_code, 200)
        self.assertEqual(self.page.get(desk('projects'), {'q': 'cof\x00fee'}).context['q'], 'coffee')
        self.assertContains(self.page.get(desk('projects'), {'q': 'tea'}), 'Show all label projects')

    def test_the_button_to_the_guide_says_what_can_be_done(self):
        project = self.new_project()
        self.assertNotContains(self.page.get(desk('project', project)), 'Read the versions')
        guide = guides.save_draft(project, text='Mark it.', labels=LABELS, by=self.coordinator)
        self.assertContains(self.page.get(desk('project', project)), 'Read and send')
        guides.send(guide, by=self.coordinator)
        self.assertNotContains(self.page.get(desk('project', project)), 'Read and send')

    def test_the_lists_need_the_same_queries_for_any_number_of_rows(self):
        project = self.running(items=1)
        first = project.batches.get()
        addresses = [desk('projects'), desk('project', project), desk('batch', first), desk('guide', project)]

        def grow(number):
            Result.objects.create(
                project=project, number=number, format='csv', status='failed', ends_on='2099-01-01'
            )
            batches.create_batch(project, by=self.manager)
            self.upload(project.engagement)

        def count() -> list[int]:
            counts = []
            for address in addresses:
                self.page.get(address)
                with self.assertNumQueries(FewerThan(70)) as seen:
                    self.page.get(address)
                counts.append(len(seen))
            return counts

        grow(1)
        before = count()
        self.running(items=1)
        self.join(project, self.cara)
        Annotator.objects.create(project=project, person=self.cara)
        for number in range(2, 5):
            grow(number)
        guides.save_draft(project, text='x', labels=LABELS, by=self.manager)
        source = self.upload(project.engagement, 4)
        Item.objects.bulk_create(Item(project=project, batch=first, source=row) for row in source)
        self.assertEqual(count(), before)

    def test_messages_to_staff_lead_to_the_project(self):
        project = self.running(items=1)
        told = Notification.objects.filter(recipient=self.coordinator).latest('created_at')
        self.assertEqual(told.link_url, desk('project', project))


class KnownAnswerTests(PageTestCase):
    def setUp(self):
        super().setUp()
        self.annotation = project = self.new_project(Kind.BOXES)
        self.join(project, self.checker, role=CHECKER)
        self.agreed_guide(project)
        self.batch = self.fill(project, work=3)
        self.items = list(self.batch.items.order_by('pk'))
        self.page = self.browser(self.checker)

    def save(self, item, use='test', answer=None):
        return self.send(self.page, check('save_known', item), {'use': use, 'answer': answer or boxes(box())})

    def test_give_change_and_drop(self):
        first, second, third = self.items
        self.assertEqual(self.save(first).json(), {'next': check('known', second)})
        data = self.page.get(check('known', first)).context['data']
        self.assertEqual(data['answer'], boxes(box()), 'to change it')
        self.save(first, 'hidden', boxes(box(1, 1)))
        first.refresh_from_db()
        self.assertEqual((first.use, first.final_answer), ('hidden', boxes(box(1, 1))))
        self.assertEqual(self.save(third).json(), {'next': check('batch', self.batch)})
        page = self.page.get(check('batch', self.batch), {'show': 'known'})
        self.assertEqual(len(page.context['page_obj']), 2)
        self.page.post(check('batch', self.batch), {'step': 'drop', 'target': first.pk})
        first.refresh_from_db()
        self.assertEqual((first.use, first.status, first.final_answer), ('work', 'open', None))

    def test_what_the_browser_sends_is_checked(self):
        address = check('save_known', self.items[0])
        for body in (
            {}, {'use': 'test'}, {'use': 'work', 'answer': boxes(box())}, {'use': ['test'], 'answer': boxes(box())},
            {'use': 'test', 'answer': RUST}, {'use': 'test', 'answer': boxes(box(x=59))}, {'use': 'x', 'answer': None},
            {'use': 'test', 'answer': boxes(), 'more': 1},
        ):
            self.assertEqual(self.send(self.page, address, body).status_code, 409, body)
        self.assertFalse(Item.objects.exclude(use='work').exists())

    def test_not_after_the_batch_is_open_and_not_without_a_guide(self):
        Batch.objects.filter(pk=self.batch.pk).update(status='open', safeguard_name='x', safeguard_at=timezone.now())
        self.assertRedirects(self.page.get(check('known', self.items[0])), check('batch', self.batch))
        self.assertEqual(self.save(self.items[0]).status_code, 409)
        self.assertContains(self.page.get(check('batch', self.batch)), 'stay as they are')
        other = self.new_project()
        self.join(other, self.checker, role=CHECKER)
        batch = self.fill(other, work=1)
        self.assertContains(self.page.get(check('batch', batch)), 'agree to the label guide first')
        self.assertRedirects(self.page.get(check('known', batch.items.get())), check('batch', batch))

    def test_the_checker_reads_no_file_name_and_no_client(self):
        for address in (check('batch', self.batch), check('known', self.items[0])):
            text = self.page.get(address).content.decode()
            for secret in (self.client_org.name, self.annotation.engagement.request.reference, self.items[0].source.name):
                self.assertNotIn(secret, text)


class ClinicianTests(PageTestCase):
    division_slug = 'health'

    def setUp(self):
        super().setUp()
        self.annotation = self.new_project()
        self.home = desk('project', self.annotation)
        self.page = self.browser(self.manager)
        self.fields = {'step': 'add-clinician', 'email': self.clinician.email, 'confirmed_name': 'Mary Manager', 'agree': 'on'}

    def may(self, action=CHECK_CLINICAL) -> bool:
        from accounts.access import can

        self.clinician._live_grants = None
        return can(self.clinician, action, self.annotation)

    def test_the_page_asks_for_a_confirmation_in_words(self):
        page = self.page.get(self.home)
        self.assertContains(page, CLINICIAN_STATEMENT)
        self.assertContains(page, 'responsible')
        for left_out in ('agree', 'confirmed_name'):
            fields = {key: value for key, value in self.fields.items() if key != left_out}
            self.assertContains(self.page.post(self.home, fields), 'was not saved')
        self.assertFalse(self.may())
        self.page.post(self.home, self.fields)
        self.assertTrue(self.may())
        row = ClinicianConfirmation.objects.get()
        self.assertEqual(
            (row.project, row.clinician, row.confirmed_by, row.confirmed_name, row.statement),
            (self.annotation, self.clinician, self.manager, 'Mary Manager', CLINICIAN_STATEMENT),
        )
        self.assertContains(self.page.get(self.home), 'Confirmed as a clinician by Mary Manager')
        self.assertTrue(AuditEvent.objects.filter(action='annotation.clinician_confirmed', actor=self.manager).exists())

    def test_there_is_no_way_around_it(self):
        with self.assertRaisesMessage(StepRefused, 'full name'):
            projects.add_member(self.annotation, self.clinician.email, CLINICIAN, by=self.manager)
        answer = self.page.post(self.home, {'step': 'add-member', 'email': self.clinician.email, 'role': CLINICIAN})
        self.assertContains(answer, 'was not saved')
        # The role can also be granted elsewhere, for example by a superuser. Alone it decides nothing.
        grant_role(self.clinician, CLINICIAN, self.annotation, by=self.manager)
        self.assertFalse(self.may())
        self.assertTrue(self.may(CHECK))
        self.assertContains(self.page.get(self.home), 'Nobody confirmed that this person is a clinician')
        # A confirmation counts for one project only.
        other = self.new_project()
        self.join(other, self.clinician, role=CLINICIAN)
        self.assertFalse(self.may())

    def test_a_refused_role_leaves_no_confirmation(self):
        with self.assertRaises(StepRefused):
            projects.add_member(self.annotation, self.owner.email, CLINICIAN, confirmed_name='M', by=self.manager)
        self.assertFalse(ClinicianConfirmation.objects.exists())

    def test_both_people_find_it_in_the_export_of_their_data(self):
        self.page.post(self.home, self.fields)
        for person in (self.clinician, self.manager):
            section = collect_personal_data(person.email)['sections']['annotation_clinicians']
            self.assertEqual(section['records'][0]['statement'], CLINICIAN_STATEMENT)


class ClientPageTests(ResultTestCase, PageTestCase):
    def test_the_client_never_sees_people_scores_or_checks(self):
        project = self.running(items=4, hidden=1)
        for person in (self.anna, self.ben):
            self.answer(project, person, RUST)
        agreement = Agreement.objects.create(project=project, method='kappa', items=2, same=1, score=0.123)
        page = self.browser(self.owner).get(client('labels', project))
        text = page.content.decode()
        shown = re.search(r'<main\b.*</main>', text, re.DOTALL).group()
        shown = shown.replace('type="hidden"', '').replace('aria-hidden', '').casefold()
        for secret in (
            self.anna.email, self.ben.email, self.checker.email, self.coordinator.email, str(self.anna.pk), 'anna',
            'percent', 'hidden', 'known', 'annotator', 'agreement between', f'{agreement.score}', 'items/',
        ):
            self.assertNotIn(secret, shown, secret)

    def test_the_progress_does_not_tell_how_many_checks_there_are(self):
        project = self.running(items=4, hidden=1)
        def seen():
            return for_client(batches_with_counts(project).get())
        self.assertEqual((seen().total, seen().done), (10, 0), 'six answers are known, and none is counted yet')
        for number in range(1, 5):
            for person in (self.anna, self.ben):
                self.answer(project, person, RUST)
            self.assertEqual(seen().done, 10 * number // 4)
        self.assertEqual(seen().done, seen().total)
        preparing = self.fill(project, work=1, test=2)
        self.assertEqual(for_client(batches_with_counts(project).get(pk=preparing.pk)).done, 0)

    def test_send_the_guide_back(self):
        project = self.new_project()
        guide = guides.send(
            guides.save_draft(project, text='First.', labels=LABELS, by=self.coordinator), by=self.coordinator
        )
        address = client('labels', project)
        owner = self.browser(self.owner)
        reviewer = self.browser(self.reviewer).get(address)
        self.assertContains(reviewer, 'First.')
        self.assertNotContains(reviewer, 'name="step"')
        self.assertRedirects(
            owner.post(address, {'step': 'ask-changes', 'target': guide.pk, 'note': 'Add mould <b>'}), address
        )
        self.assertContains(self.browser(self.manager).get(desk('guide', project)), 'Add mould &lt;b&gt;')
        again = owner.post(address, {'step': 'agree', 'target': guide.pk, 'full_name': 'O', 'agree': 'on'})
        self.assertEqual(again.status_code, 200)
        guide.refresh_from_db()
        self.assertEqual(guide.status, 'returned')
        guides.save_draft(project, text='Not for the client yet.', labels=LABELS, by=self.coordinator)
        self.assertNotContains(owner.get(address), 'Not for the client yet.')

    def test_the_email_about_the_guide_leads_to_the_page(self):
        project = self.new_project()
        with mock.patch('services.tasks.send_email.delay') as send, self.captureOnCommitCallbacks(execute=True):
            guides.send(
                guides.save_draft(project, text='x', labels=LABELS, by=self.coordinator), by=self.coordinator
            )
        self.assertTrue(send.call_args.args[3].endswith(client('labels', project)))

    def test_the_page_needs_the_same_queries_for_any_number_of_rows(self):
        project = self.finished(items=1)
        address, owner = client('labels', project), self.browser(self.owner)
        milestones = list(project.engagement.milestones.all())
        results.deliver(project, [self.ask(project)], milestones[0], note='x', by=self.coordinator)
        batches.create_batch(project, by=self.coordinator)
        owner.get(address)
        with self.assertNumQueries(FewerThan(60)) as one:
            owner.get(address)
        delivery = project.results.get().delivery
        for number in range(3):
            batches.create_batch(project, by=self.coordinator)
            row = self.ask(project)
            Result.objects.filter(pk=row.pk).update(delivery=delivery)
        with self.assertNumQueries(len(one)):
            page = owner.get(address)
        self.assertEqual((len(page.context['progress']), len(page.context['results'])), (5, 4))

    def test_the_links_on_the_page_of_the_service_project(self):
        project = self.new_project(name='Leaf set')
        address = reverse('partner_portal:service_request', args=[project.engagement.request_id])
        self.assertContains(self.browser(self.owner).get(address), client('labels', project))
        desk_page = reverse('services:request', args=[project.engagement.request_id])
        page = self.browser(self.member).get(desk_page)
        self.assertNotContains(page, desk('project', project))
        self.assertNotContains(page, reverse('annotation:new', args=[project.engagement.request_id]))
        grant(self.member, 'service-coordinator', self.division)
        self.assertContains(self.browser(self.member).get(desk_page), desk('project', project))


class LabelRowTests(PageTestCase):
    def test_a_label_row_of_a_claimed_item_is_not_touched_by_a_page(self):
        """Opening the pages of a manager changes nothing."""
        project = self.running(items=2)
        label = self.claim_work(project, self.anna)
        before = Label.objects.filter(pk=label.pk).values().get()
        browser = self.browser(self.manager)
        for address in (desk('project', project), desk('batch', label.item.batch), desk('item', label.item), desk('content', label.item)):
            self.assertEqual(browser.get(address).status_code, 200)
        self.assertEqual(Label.objects.filter(pk=label.pk).values().get(), before)
