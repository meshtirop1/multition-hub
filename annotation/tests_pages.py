"""The pages in both portals: what they send to a browser, and what they never send."""

import json
import re
import uuid
from unittest import mock

from django.test import Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from accounts.portals import INTERNSHIPS
from annotation import batches, checking, guides, projects, work
from annotation.access_rules import CHECKER
from annotation.models import Annotator, Item, Label
from annotation.pages import PAGE_POLICY
from annotation.states import StepRefused
from annotation.testing import HEALTHY, LABELS, RUST, AnnotationTestCase, Kind, box, boxes
from annotation.tests_access import place
from internships.models import InternshipNotification
from multition.testing import make_user
from workspace.models import Notification

WORKSPACE, INTERN_PORTAL = '/workspace/labelling/', '/internships/portal/labelling/'


class PageTestCase(AnnotationTestCase):
    def browser(self, person=None) -> Client:
        client = Client()
        if person is not None:
            client.force_login(person)
        return client

    def send(self, client, address: str, body=None, **extra):
        return client.post(address, json.dumps(body or {}), content_type='application/json', **extra)

    def take(self, client, project, *, hidden: bool = False, base: str = WORKSPACE) -> dict:
        """The next task as the browser gets it: an ordinary item, or a hidden check."""
        rate = mock.patch('annotation.work._hidden_rate', return_value=int(hidden))
        with rate, mock.patch('annotation.work.WINDOW', 1):
            task = self.send(client, f'{base}{project.pk}/next/').json()['task']
        self.assertEqual(Label.objects.get(pk=task['id']).item.use, 'hidden' if hidden else 'work')
        return task

    def assert_private(self, response):
        """The middleware writes the workspace header in its own words, with the same meaning."""
        kept = {part.strip() for part in response['Cache-Control'].split(',')}
        self.assertLessEqual({'private', 'no-store'}, kept, response.request['PATH_INFO'])


class LabellingPageTests(PageTestCase):
    def test_the_way_through_the_pages(self):
        project = self.running(Kind.BOXES, items=2)
        client = self.browser(self.anna)
        page = client.get(WORKSPACE)
        self.assertContains(page, project.name)
        self.assertContains(page, f'{WORKSPACE}{project.pk}/guide/')
        self.assertContains(client.get(f'{WORKSPACE}{project.pk}/'), 'data-annotate="label"')
        self.assertContains(client.get(f'{WORKSPACE}{project.pk}/guide/'), 'Mark what you see.')
        self.assertContains(client.get(f'{WORKSPACE}{project.pk}/numbers/'), '100 percent')

        task = self.take(client, project)
        self.assertEqual(set(task), {'id', 'test', 'width', 'height', 'guide', 'labels', 'until', 'addresses'})
        self.assertEqual(client.get(task['addresses']['content'])['Content-Type'], 'image/png')
        self.assertIn('until', self.send(client, task['addresses']['keep']).json())
        with mock.patch('annotation.work._hidden_rate', return_value=0):
            reply = self.send(client, task['addresses']['save'], boxes(box()))
        self.assertNotEqual(reply.json()['task']['id'], task['id'], 'the next one comes with the same reply')
        self.assertEqual(Label.objects.get(pk=task['id']).answer, boxes(box()))

    def test_sending_the_same_answer_again_is_fine(self):
        """The browser repeats it when the connection broke before the reply came."""
        project = self.running(items=2)
        client = self.browser(self.anna)
        task = self.take(client, project)
        first = self.send(client, task['addresses']['save'], RUST)
        again = self.send(client, task['addresses']['save'], RUST)
        self.assertEqual(first.json()['task']['id'], again.json()['task']['id'])
        other = self.send(client, task['addresses']['save'], HEALTHY)
        self.assertEqual((other.status_code, other.json()), (409, {'message': work.ALREADY_SENT, 'over': True}))
        self.assertEqual(Label.objects.get(pk=task['id']).answer, RUST)

    def test_what_the_browser_sends_is_checked(self):
        project = self.running(Kind.BOXES)
        client = self.browser(self.anna)
        task = self.take(client, project)
        for body in (
            b'', b'{', b'[]', b'{"boxes": 1}', json.dumps(RUST).encode(), json.dumps(boxes(box(x=-1))).encode(),
            json.dumps(boxes(box(x=50, w=11))).encode(), json.dumps(boxes(box(label='x'))).encode(), b' ' * 300_000,
        ):
            with self.subTest(body=body[:40]):
                reply = client.post(task['addresses']['save'], body, content_type='application/json')
                self.assertEqual((reply.status_code, reply.json()['over']), (409, False))
        for note in (None, {}, {'note': 5}, []):
            self.assertEqual(self.send(client, task['addresses']['ask'], note).status_code, 409)
        self.assertEqual(Label.objects.get(pk=task['id']).status, 'claimed')
        self.send(client, task['addresses']['ask'], {'note': 'Is this\x00 rust?'})
        self.assertEqual(Label.objects.get(pk=task['id']).note, 'Is this rust?', 'PostgreSQL refuses the zero character')

    def test_nothing_changes_without_the_token_of_the_page(self):
        project = self.running()
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.anna)
        self.assertEqual(self.send(client, f'{WORKSPACE}{project.pk}/next/').status_code, 403)
        self.assertFalse(Label.objects.filter(annotator__person=self.anna, status='claimed').exists())

    def test_the_reason_when_there_is_no_task(self):
        project = self.running(items=1)
        client = self.browser(self.anna)
        address = f'{WORKSPACE}{project.pk}/next/'
        Annotator.objects.filter(person=self.anna).update(status='paused')
        self.assertEqual(self.send(client, address).json(), {'task': None, 'message': work.PAUSED})
        Annotator.objects.filter(person=self.anna).update(status='working')
        reply = self.send(client, self.take(client, project)['addresses']['save'], RUST)
        self.assertIn('nothing left', reply.json()['message'])

    def test_after_the_time_the_page_goes_on(self):
        project = self.running(items=1)
        client = self.browser(self.anna)
        for hidden in (False, True):
            task = self.take(client, project, hidden=hidden)
            Label.objects.filter(pk=task['id']).update(expires_at=timezone.now())
            for name in ('save', 'ask', 'keep'):
                reply = self.send(client, task['addresses'][name], {'note': ''} if name == 'ask' else RUST)
                self.assertEqual((reply.status_code, reply.json()), (409, {'message': work.TIME_OVER, 'over': True}))
            self.assertEqual(client.get(task['addresses']['content']).status_code, 409)

    def test_the_list_needs_the_same_queries_for_any_number_of_projects(self):
        client = self.browser(self.anna)
        self.running()
        client.get(WORKSPACE)
        with self.assertNumQueries(FewerThan(40)) as one:
            client.get(WORKSPACE)
        self.running()
        self.running()
        with self.assertNumQueries(len(one)):
            self.assertEqual(len(client.get(WORKSPACE).context['rows']), 3)


class FewerThan(int):
    """An upper limit for ``assertNumQueries``."""

    def __eq__(self, other):
        return other < int(self)

    __hash__ = int.__hash__


class SecretPageTests(PageTestCase):
    """An ordinary item and a hidden check must look the same in everything that reaches the browser."""

    # Different for every request, whatever it is about.
    CHANGING = {'X-Request-ID', 'Content-Length'}

    def seen(self, response) -> dict:
        """Everything of one response, with the random and moving parts replaced."""
        text = '' if response['Content-Type'].startswith('image/') else response.content.decode()
        text = re.sub(r'[0-9a-f]{8}-[0-9a-f-]{27}', 'ID', text)
        text = re.sub(r'\d{4}-\d\d-\d\dT[0-9:.]+Z', 'TIME', text)
        text = re.sub(r'(name="csrfmiddlewaretoken" value=")\w+', r'\1TOKEN', text)
        text = re.sub(r'req:\w+', 'REQUEST', text)
        return {
            'status': response.status_code, 'body': text, 'cookies': sorted(response.cookies),
            'headers': {name: value for name, value in response.headers.items() if name not in self.CHANGING},
        }

    def walk(self, person, project, *, hidden: bool, last: str, base: str) -> list[dict]:
        """One item from the claim to the end. ``last`` is how it ends."""
        client = self.browser(person)
        rate = mock.patch('annotation.work._hidden_rate', return_value=int(hidden))
        seen = []
        with rate, mock.patch('annotation.work.WINDOW', 1):
            first = self.send(client, f'{base}{project.pk}/next/')
            task = first.json()['task']
            self.assertEqual(Label.objects.get(pk=task['id']).item.use, 'hidden' if hidden else 'work')
            seen.append(self.seen(first))
            seen.append(self.seen(client.get(f'{base}{project.pk}/')))
            content = client.get(task['addresses']['content'])
            self.assertTrue(content.content)
            seen += [self.seen(content), self.seen(self.send(client, task['addresses']['keep']))]
            body = {'right': RUST, 'wrong': HEALTHY, 'asked': {'note': 'Not sure'}, 'mistake': {'label': 'x'}}[last]
            address = task['addresses']['ask' if last == 'asked' else 'save']
        with mock.patch('annotation.work._hidden_rate', return_value=0):  # What follows is an ordinary item for both.
            seen += [self.seen(self.send(client, address, body)) for _twice in range(2)]
        seen += [self.seen(client.get(task['addresses']['content'])), self.seen(client.get(base))]
        seen.append(self.seen(client.get(f'{base}{project.pk}/numbers/')))
        return seen

    def test_an_ordinary_item_and_a_hidden_check_are_the_same_for_the_browser(self):
        project = self.running(items=3, hidden=1)
        for last in ('right', 'wrong', 'asked', 'mistake'):
            seen = []
            for hidden in (False, True):
                Label.objects.filter(annotator__person=self.anna, attempt=None).delete()
                Item.objects.filter(project=project, use='work').update(status='open', review_reason='')
                seen.append(self.walk(self.anna, project, hidden=hidden, last=last, base=WORKSPACE))
            with self.subTest(last=last):
                self.assertEqual(seen[0], seen[1])

    def test_no_page_names_the_client_the_file_or_the_item(self):
        project = self.running(Kind.TEXT_CLASS, items=2)
        client = self.browser(self.anna)
        answers = [client.get(f'{WORKSPACE}{path}') for path in ('', f'{project.pk}/', f'{project.pk}/guide/', f'{project.pk}/numbers/')]
        for hidden in (False, True):
            task = self.take(client, project, hidden=hidden)
            answers.append(client.get(task['addresses']['content']))
            with mock.patch('annotation.work._hidden_rate', return_value=1):  # The next one is the hidden check.
                answers.append(self.send(client, task['addresses']['save'], RUST))
        items = Item.objects.filter(project=project).select_related('source')
        secrets = {
            self.client_org.name, str(self.client_org.pk), project.engagement.request.reference, str(project.engagement_id),
            self.ben.email, str(self.ben.pk), self.owner.email,
            *(str(item.pk) for item in items), *(str(item.source_id) for item in items),
            *(item.source.name for item in items), *(item.stored.name for item in items if item.stored),
        }
        for answer in answers:
            text = answer.content.decode() + str(answer.headers)
            for secret in secrets:
                self.assertNotIn(secret, text, answer.request['PATH_INFO'])

    def test_the_content_is_served_with_care(self):
        for kind, expected in ((Kind.IMAGE_CLASS, 'image/png'), (Kind.TEXT_CLASS, 'text/plain; charset=utf-8')):
            project = self.running(kind, items=2)
            anna, ben = self.browser(self.anna), self.browser(self.ben)
            address = self.take(anna, project)['addresses']['content']
            response = anna.get(address)
            self.assert_private(response)
            self.assertEqual(response['Content-Type'], expected)
            self.assertEqual(response['X-Content-Type-Options'], 'nosniff')
            self.assertIn("default-src 'none'", response['Content-Security-Policy'])
            for name in ('Content-Disposition', 'Last-Modified', 'ETag'):
                self.assertNotIn(name, response)
            for other in (ben, self.browser(self.checker), self.browser(self.manager), self.browser(self.owner)):
                self.assertNotEqual(other.get(address).status_code, 200)
            self.send(anna, address.replace('content', 'save'), RUST)
            self.assertEqual(anna.get(address).status_code, 409, 'only while the person holds it')

    def test_a_text_is_never_part_of_the_page(self):
        project = self.running(Kind.TEXT_CLASS, items=1)
        client = self.browser(self.anna)
        task = self.take(client, project)
        self.assertNotIn('Text number', client.get(f'{WORKSPACE}{project.pk}/').content.decode())
        self.assertIn('Text number', client.get(task['addresses']['content']).content.decode())


class PolicyTests(PageTestCase):
    def pages(self):
        project = self.running(items=1)
        self.answer(project, self.anna, RUST)
        self.answer(project, self.ben, HEALTHY)
        item = checking.queue(project, by=self.checker).get()
        anna, checker = self.browser(self.anna), self.browser(self.checker)
        for path in ('', f'{project.pk}/', f'{project.pk}/guide/', f'{project.pk}/numbers/'):
            yield anna.get(f'{WORKSPACE}{path}')
        for name, args in (('projects', []), ('project', [project.pk]), ('item', [item.pk])):
            yield checker.get(reverse(f'checking:{name}', args=args))

    def test_no_script_in_a_page_and_no_other_address(self):
        for page in self.pages():
            with self.subTest(path=page.request['PATH_INFO']):
                self.assertEqual(page.status_code, 200)
                self.assert_private(page)
                self.assertEqual(page['Content-Security-Policy'], PAGE_POLICY)
                text = page.content.decode()
                for tag in re.findall(r'<script\b[^>]*>', text):
                    self.assertTrue('src="/static/' in tag or 'type="application/json"' in tag, tag)
                self.assertNotRegex(text, r'\son\w+=')
                self.assertNotRegex(text, r'(?:src|srcset)="(?:https?:|//|data:|blob:)')
                ids = re.findall(r'\sid="([^"]+)"', text)
                self.assertEqual(len(ids), len(set(ids)), 'every id is there once')

    def test_the_policy_allows_nothing_from_elsewhere(self):
        for word in ('http', 'data:', 'blob:', 'unsafe-eval', '*'):
            self.assertNotIn(word, PAGE_POLICY)
        self.assertIn("script-src 'self';", PAGE_POLICY)


class PortalTests(PageTestCase):
    """The same views under the address of each portal, with the session of that portal."""

    def intern(self, email='ines@school.example', status='active') -> User:
        person = make_user(email, portal=INTERNSHIPS)
        if status:
            place(person, status)
        return person

    def test_an_intern_labels_in_the_internship_portal(self):
        project = self.running(items=2, open_to_interns=True)
        intern = self.intern()
        self.join(project, intern)
        self.pass_test(project, intern)
        client = self.browser(intern)
        page = client.get(INTERN_PORTAL)
        self.assertContains(page, f'{INTERN_PORTAL}{project.pk}/')
        self.assertNotContains(page, WORKSPACE)
        self.assertContains(client.get('/internships/portal/applicant/'), INTERN_PORTAL)
        for path in ('', 'guide/', 'numbers/'):
            page = client.get(f'{INTERN_PORTAL}{project.pk}/{path}')
            self.assertEqual(page.status_code, 200)
            self.assert_private(page)
            self.assertNotContains(page, WORKSPACE)
        task = self.take(client, project, base=INTERN_PORTAL)
        for address in task['addresses'].values():
            self.assertTrue(address.startswith(INTERN_PORTAL))
        content = client.get(task['addresses']['content'])
        self.assertEqual(content['Cache-Control'], 'private, no-store')
        self.send(client, task['addresses']['save'], RUST)
        self.assertTrue(Label.objects.get(pk=task['id']).by_intern)

    def test_the_account_of_an_intern_never_opens_the_workspace(self):
        project = self.running(open_to_interns=True)
        intern = self.intern()
        self.join(project, intern)
        client = self.browser(intern)
        for path in (WORKSPACE, f'{WORKSPACE}{project.pk}/', '/workspace/checking/'):
            self.assertRedirects(client.get(path), f'/workspace/login/?next={path}', fetch_redirect_response=False)

    def test_the_role_needs_a_running_placement_and_an_open_project(self):
        project, closed = self.running(open_to_interns=True), self.running()
        for number, status in enumerate(('', 'onboarding', 'paused', 'completed')):
            with self.subTest(status=status), self.assertRaises(StepRefused):
                projects.add_member(project, self.intern(f'i{number}@school.example', status).email, 'annotator', by=self.manager)
        intern = self.intern()
        with self.assertRaises(StepRefused):
            projects.add_member(closed, intern.email, 'annotator', by=self.manager)
        with self.assertRaises(StepRefused):
            projects.add_member(project, intern.email, CHECKER, by=self.manager)
        projects.add_member(project, intern.email, 'annotator', by=self.manager)

    def test_the_pages_close_when_the_placement_ends(self):
        project = self.running(open_to_interns=True)
        intern = self.intern()
        self.join(project, intern)
        client = self.browser(intern)
        self.assertEqual(client.get(f'{INTERN_PORTAL}{project.pk}/').status_code, 200)
        intern.internship_enrollments.update(status='completed')
        self.assertEqual(client.get(f'{INTERN_PORTAL}{project.pk}/').status_code, 404)
        self.assertEqual(self.send(client, f'{INTERN_PORTAL}{project.pk}/next/').status_code, 404)
        self.assertContains(client.get(INTERN_PORTAL), 'no labelling work for you')

    def test_checkers_have_no_page_in_the_internship_portal(self):
        for path in ('checking/', 'portal/checking/', 'portal/labelling/checking/', 'portal/labelling/items/'):
            self.assertEqual(self.browser(self.manager).get(f'/internships/{path}').status_code, 404)

    def test_messages_lead_to_the_own_portal(self):
        project = self.running(open_to_interns=True)
        intern = self.intern()
        self.join(project, intern)
        self.assertEqual(
            InternshipNotification.objects.get(recipient=intern).target_url, f'{INTERN_PORTAL}{project.pk}/'
        )
        self.assertFalse(Notification.objects.filter(recipient=intern).exists())
        told = Notification.objects.filter(recipient=self.anna).values_list('link_url', flat=True)
        self.assertIn(f'{WORKSPACE}{project.pk}/', told)


class OutsiderPageTests(PageTestCase):
    def test_who_gets_nothing(self):
        project = self.running(items=1)
        self.answer(project, self.anna, RUST)
        self.answer(project, self.ben, HEALTHY)
        item = checking.queue(project, by=self.checker).get()
        label = Label.objects.filter(annotator__person=self.anna).first()
        theirs = {
            'screen': project.pk, 'next': project.pk, 'guide': project.pk, 'numbers': project.pk,
            'content': label.pk, 'save': label.pk, 'ask': label.pk, 'keep': label.pk,
        }
        posts = {'next', 'save', 'ask', 'keep'}
        for person in (self.cara, self.checker, self.manager, self.coordinator, self.owner, None):
            client = self.browser(person)
            for name, pk in theirs.items():
                with self.subTest(person=person, name=name):
                    address = reverse(f'labelling:{name}', args=[pk])
                    reply = self.send(client, address, RUST) if name in posts else client.get(address)
                    if person is None:
                        self.assertRedirects(reply, f'/workspace/login/?next={address}', fetch_redirect_response=False)
                    else:
                        self.assertIn(reply.status_code, (403, 404))
        checks = [
            ('get', reverse('checking:project', args=[project.pk])), ('get', reverse('checking:item', args=[item.pk])),
            ('get', reverse('checking:content', args=[item.pk])), ('post', reverse('checking:settle', args=[item.pk])),
            ('post', reverse('checking:project', args=[project.pk])), ('get', reverse('checking:projects')),
        ]
        for person in (self.anna, self.cara, self.manager, self.owner):
            client = self.browser(person)
            for method, address in checks:
                with self.subTest(person=person, address=address):
                    self.assertIn(getattr(client, method)(address).status_code, (403, 404))

    def test_an_item_of_the_other_annotator_of_the_same_project(self):
        project = self.running(items=1)
        label, ben = self.claim_work(project, self.anna), self.browser(self.ben)
        self.assertEqual(self.claim_work(project, self.ben).item_id, label.item_id, 'even when both have the same item')
        unknown = uuid.uuid4()
        for name, method, body in (
            ('content', 'get', None), ('save', 'post', RUST), ('ask', 'post', {'note': ''}), ('keep', 'post', {}),
        ):
            # The id of the item itself opens nothing either, and none of them differs from an id that does not exist.
            for pk in (label.pk, label.item_id, unknown):
                with self.subTest(name=name, pk=pk):
                    address = reverse(f'labelling:{name}', args=[pk])
                    reply = ben.get(address) if method == 'get' else self.send(ben, address, body)
                    self.assertEqual(reply.status_code, 404)
        label.refresh_from_db()
        self.assertEqual((label.status, label.answer), ('claimed', None))

    def test_an_item_that_was_taken_back_shows_nothing_and_takes_nothing(self):
        def taken_out(project, label):
            batches.withdraw_item(label.item, reason='A face', by=self.coordinator)

        def closed(project, label):
            batches.close_early(label.item.batch, reason='x', by=self.coordinator)

        def stopped(project, label):
            projects.stop(project, reason='A secret reason', by=self.coordinator)

        def left_the_team(project, label):
            projects.remove_member(project, self.anna.pk, by=self.manager)

        for end, status in ((taken_out, 409), (closed, 409), (stopped, 409), (left_the_team, 404)):
            project = self.running(items=2)
            client = self.browser(self.anna)
            task = self.take(client, project)
            label = Label.objects.get(pk=task['id'])
            self.assertEqual(client.get(task['addresses']['content']).status_code, 200)
            end(project, label)
            with self.subTest(end=end.__name__):
                replies = [
                    client.get(task['addresses']['content']), self.send(client, task['addresses']['keep']),
                    self.send(client, task['addresses']['ask'], {'note': 'x'}),
                    self.send(client, task['addresses']['save'], RUST),
                ]
                self.assertEqual({reply.status_code for reply in replies}, {status})
                for reply in replies:
                    self.assertNotIn('A secret reason', reply.content.decode())
                    self.assertNotIn('A face', reply.content.decode())
                label.refresh_from_db()
                self.assertIsNone(label.answer)

    def test_an_id_that_does_not_exist_gets_the_same_answer(self):
        project = self.running()
        client = self.browser(self.cara)
        for name, pk in (('screen', project.pk), ('content', Label.objects.first().pk)):
            real = client.get(reverse(f'labelling:{name}', args=[pk]))
            unknown = client.get(reverse(f'labelling:{name}', args=[uuid.uuid4()]))
            self.assertEqual((real.status_code, unknown.status_code), (404, 404))

    def test_a_link_never_changes_anything(self):
        project = self.running()
        client = self.browser(self.anna)
        label = self.claim_work(project, self.anna)
        for name, pk in (('next', project.pk), ('save', label.pk), ('ask', label.pk), ('keep', label.pk)):
            self.assertEqual(client.get(reverse(f'labelling:{name}', args=[pk])).status_code, 405)


class CheckingPageTests(PageTestCase):
    def disagreement(self, project, first=RUST, second=HEALTHY) -> Item:
        a, b = self.claim_work(project, self.anna), self.claim_work(project, self.ben)
        self.assertEqual(a.item_id, b.item_id)
        work.save_label(a, first, by=self.anna)
        work.save_label(b, second, by=self.ben)
        return a.item

    def test_both_answers_side_by_side_without_names(self):
        project = self.running(Kind.BOXES, items=2)
        item = self.disagreement(project, boxes(box()), boxes(box(30, 20, 20, 10, label='healthy')))
        client = self.browser(self.checker)
        page = client.get(reverse('checking:item', args=[item.pk]))
        self.assertContains(page, 'Answer A')
        self.assertContains(page, 'Answer B')
        text = page.content.decode()
        for secret in (
            self.anna.email, self.anna.full_name, self.ben.email, self.ben.full_name, str(self.anna.pk),
            self.client_org.name, project.engagement.request.reference,
            *(str(pk) for pk in Label.objects.values_list('pk', flat=True)),
            *(str(pk) for pk in Annotator.objects.values_list('pk', flat=True)),
        ):
            self.assertNotIn(secret, text)
        self.assertEqual(client.get(reverse('checking:content', args=[item.pk]))['Content-Type'], 'image/png')

    def test_deciding_leads_to_the_next_one(self):
        project = self.running(items=2)
        first, second = self.disagreement(project), self.disagreement(project)
        client = self.browser(self.checker)
        page = client.get(reverse('checking:project', args=[project.pk]))
        self.assertEqual([row.pk for row in page.context['waiting']], [first.pk, second.pk], 'in the order they came')
        settle = reverse('checking:settle', args=[first.pk])
        reply = self.send(client, settle, RUST)
        self.assertEqual(reply.json(), {'next': reverse('checking:item', args=[second.pk])})
        first.refresh_from_db()
        self.assertEqual((first.final_answer, first.settled_by), (RUST, self.checker))
        again = self.send(client, settle, HEALTHY)
        self.assertEqual((again.status_code, again.json()), (409, {'message': checking.DECIDED, 'over': True}))
        self.assertContains(client.get(reverse('checking:item', args=[first.pk])), 'nothing to decide')
        reply = self.send(client, reverse('checking:settle', args=[second.pk]), RUST)
        self.assertEqual(reply.json(), {'next': reverse('checking:project', args=[project.pk])})

    def test_a_question_is_shown_as_plain_words(self):
        project = self.running(items=1)
        label = self.claim_work(project, self.anna)
        work.ask_checker(label, note='<b onclick="x()">Rust?</b></script>', by=self.anna)
        page = self.browser(self.checker).get(reverse('checking:item', args=[label.item_id]))
        self.assertContains(page, 'This person was not sure')
        self.assertContains(page, '&lt;b onclick=')
        self.assertNotContains(page, '<b onclick')

    def test_an_answer_with_a_label_of_an_older_guide_can_be_shown(self):
        project = self.running(items=1)
        label = self.claim_work(project, self.anna)
        work.save_label(label, HEALTHY, by=self.anna)
        guides.agree(guides.send(guides.save_draft(
            project, text='New words.', by=self.coordinator,
            labels=[LABELS[0] | {'code': 'rust'}, {'name': 'Mould', 'colour': '#111111'}],
        ), by=self.coordinator), full_name='Olive Owner', by=self.owner)
        work.save_label(self.claim_work(project, self.ben), RUST, by=self.ben)
        page = self.browser(self.checker).get(reverse('checking:item', args=[label.item_id]))
        self.assertEqual(page.context['data']['names']['healthy']['name'], 'Healthy')
        self.assertEqual([row['code'] for row in page.context['data']['labels']], ['rust', 'mould'])

    def test_nobody_decides_about_an_item_they_had(self):
        project = self.running(items=1)
        item = self.disagreement(project)
        with mock.patch('annotation.projects.can', return_value=True):
            projects.remove_member(project, self.ben.pk, by=self.manager)
            self.join(project, self.ben, role=CHECKER)
        client = self.browser(self.ben)
        self.assertEqual(len(client.get(reverse('checking:project', args=[project.pk])).context['waiting']), 0)
        for name in ('item', 'content'):
            self.assertEqual(client.get(reverse(f'checking:{name}', args=[item.pk])).status_code, 404)
        self.assertEqual(self.send(client, reverse('checking:settle', args=[item.pk]), RUST).status_code, 404)

    def test_looking_after_the_annotators(self):
        project = self.running(items=1)
        client = self.browser(self.checker)
        address = reverse('checking:project', args=[project.pk])
        anna = Annotator.objects.get(project=project, person=self.anna)
        self.assertContains(client.get(address), 'Pause the work')
        reply = client.post(address, {'step': 'pause', 'target': anna.pk, 'note': ''})
        self.assertContains(reply, 'This was not saved')
        self.assertRedirects(client.post(address, {'step': 'pause', 'target': anna.pk, 'note': 'Too fast'}), address)
        self.assertContains(client.get(address), 'Too fast')
        Notification.objects.all().delete()
        self.assertRedirects(client.post(address, {'step': 'resume', 'target': anna.pk}), address)
        self.assertEqual(
            Notification.objects.get(recipient=self.anna).link_url, reverse('labelling:screen', args=[project.pk])
        )
        anna.refresh_from_db()
        self.assertEqual(anna.status, 'working')
        other = self.running(items=1)
        foreign = Annotator.objects.get(project=other, person=self.anna)
        self.assertEqual(client.post(address, {'step': 'pause', 'target': foreign.pk, 'note': 'x'}).status_code, 404)

    def test_the_project_page_needs_the_same_queries_for_any_number_of_rows(self):
        project = self.running(items=4)
        client = self.browser(self.checker)
        address = reverse('checking:project', args=[project.pk])
        self.disagreement(project)
        client.get(address)
        with self.assertNumQueries(FewerThan(60)) as one:
            client.get(address)
        self.disagreement(project)
        self.disagreement(project)
        self.join(project, self.cara)
        self.pass_test(project, self.cara)
        with self.assertNumQueries(len(one)):
            page = client.get(address)
        self.assertEqual((len(page.context['waiting']), len(page.context['people'])), (3, 3))


class ClinicalPageTests(PageTestCase):
    division_slug = 'health'

    def test_a_clinician_decides_and_a_checker_does_not(self):
        project = self.running(items=1)
        self.answer(project, self.anna, RUST)
        self.answer(project, self.ben, HEALTHY)
        item = checking.queue(project, by=self.clinician).get()
        checker, clinician = self.browser(self.checker), self.browser(self.clinician)
        self.assertContains(checker.get(reverse('checking:project', args=[project.pk])), 'a clinician decides')
        for name in ('item', 'content'):
            address = reverse(f'checking:{name}', args=[item.pk])
            self.assertEqual((checker.get(address).status_code, clinician.get(address).status_code), (404, 200))
        settle = reverse('checking:settle', args=[item.pk])
        self.assertEqual(self.send(checker, settle, RUST).status_code, 404)
        self.assertEqual(self.send(clinician, settle, RUST).status_code, 200)


class LinkTests(PageTestCase):
    def test_the_message_to_checkers_leads_to_the_project(self):
        project = self.running()
        self.join(project, self.cara)
        self.pass_test(project, self.cara, HEALTHY)
        told = Notification.objects.filter(recipient=self.checker).latest('created_at')
        self.assertEqual(told.link_url, reverse('checking:project', args=[project.pk]))

    def test_annotators_hear_that_there_is_work(self):
        project = self.running()
        Annotator.objects.filter(person=self.ben).update(status='paused')
        Notification.objects.all().delete()
        self.open(self.fill(project, work=1, hidden=1))
        told = set(Notification.objects.values_list('recipient__email', flat=True))
        self.assertIn(self.anna.email, told)
        self.assertNotIn(self.ben.email, told)
