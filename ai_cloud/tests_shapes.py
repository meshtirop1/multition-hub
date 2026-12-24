"""The declared shape: what may be declared, what goes in and what comes out."""

import json

from django.test import SimpleTestCase

from ai_cloud import shapes, test_model
from ai_cloud.shapes import ShapeError

AGE = {'name': 'age', 'type': 'whole', 'min': 18, 'max': 110, 'unit': 'years'}
SMOKES = {'name': 'smokes', 'type': 'yes_no', 'required': False, 'default': False}
SITE = {'name': 'site', 'type': 'choice', 'choices': ['left', 'right']}
LEVEL = {'name': 'level', 'type': 'number', 'min': 0, 'max': 0.1}
TABLE = {'name': 'rows', 'type': 'table', 'columns': [AGE, LEVEL]}


class DeclareTests(SimpleTestCase):
    def test_good_shapes(self):
        shapes.check_shape([AGE, SMOKES, SITE, LEVEL, TABLE])
        shapes.check_shape(test_model.INPUT)
        shapes.check_shape(test_model.OUTPUT, is_output=True)
        shapes.check_no_echo(test_model.INPUT, test_model.OUTPUT)

    def test_bad_shapes(self):
        bad = {
            'not a list': {'name': 'x'}, 'empty': [], 'not an object': ['x'], 'no name': [{'type': 'number'}],
            'odd name': [{**AGE, 'name': 'Age of <b>'}], 'twice': [AGE, AGE],
            'free text': [{'name': 'note', 'type': 'text'}], 'type is a list': [{'name': 'x', 'type': ['number']}],
            'no limits': [{'name': 'x', 'type': 'number'}], 'limits turned round': [{**AGE, 'min': 200}],
            'huge limit': [{**AGE, 'max': 10**400}], 'not finite': [{**LEVEL, 'max': float('inf')}],
            'half year': [{**AGE, 'min': 0.5}], 'long unit': [{**AGE, 'unit': 'y' * 41}],
            'unknown word': [{**AGE, 'pattern': '.*'}], 'one choice': [{**SITE, 'choices': ['left']}],
            'same choice': [{**SITE, 'choices': ['left', 'left']}], 'choice of lists': [{**SITE, 'choices': [[], {}]}],
            'table in a table': [{**TABLE, 'columns': [TABLE]}], 'no columns': [{**TABLE, 'columns': []}],
            'needed and default': [{**AGE, 'default': 20}], 'neither': [{**AGE, 'required': False}],
            'default outside': [{**AGE, 'required': False, 'default': 5}],
            'many': [{**AGE, 'name': f'n{number}'} for number in range(17)],
        }
        for name, shape in bad.items():
            with self.subTest(name), self.assertRaises(ShapeError):
                shapes.check_shape(shape)

    def test_an_output_is_always_there(self):
        with self.assertRaises(ShapeError):
            shapes.check_shape([SMOKES], is_output=True)

    def test_an_output_may_not_repeat_an_input(self):
        for output in ([AGE], [{**TABLE, 'name': 'other'}], [{**LEVEL, 'name': 'rows'}]):
            with self.subTest(output=output), self.assertRaises(ShapeError):
                shapes.check_no_echo([TABLE], output)


class InputTests(SimpleTestCase):
    SHAPE = [AGE, SMOKES, SITE, TABLE]
    GOOD = {'age': 40, 'site': 'right', 'rows': [{'age': 20, 'level': 0.05}, {'age': 110, 'level': 0}]}

    def test_the_numbers_for_the_model(self):
        parts, numbers = shapes.encode(self.SHAPE, self.GOOD, max_rows=2)
        self.assertEqual(parts, [['age', [1]], ['smokes', [1]], ['site', [1]], ['rows', [2, 2]]])
        self.assertEqual(numbers, [40, 0, 1, 20, 0.05, 110, 0])

    def test_everything_else_is_refused(self):
        row = self.GOOD['rows'][0]
        for name, change in {
            'unknown field': {'name': 'Ann'}, 'too low': {'age': 5}, 'true is no number': {'age': True},
            'text': {'age': '40'}, 'half': {'age': 40.5}, 'not a number': {'age': float('nan')},
            'huge': {'age': 10**400}, 'other word': {'site': 'middle'}, 'not a word': {'site': ['left']},
            'number for yes': {'smokes': 1}, 'nothing': {'age': None}, 'no rows': {'rows': []},
            'too many rows': {'rows': [row] * 3}, 'rows are no list': {'rows': row}, 'row is no object': {'rows': [1]},
            'unknown column': {'rows': [{**row, 'name': 'Ann'}]}, 'column is missing': {'rows': [{'age': 20}]},
        }.items():
            with self.subTest(name), self.assertRaises(ShapeError) as caught:
                shapes.encode(self.SHAPE, {**self.GOOD, **change}, max_rows=2)
            self.assertNotIn('Ann', str(caught.exception))
        for data in (None, [], {}, {'age': 40}):
            with self.subTest(data=data), self.assertRaises(ShapeError):
                shapes.encode(self.SHAPE, data, max_rows=2)

    def test_there_is_a_limit_for_all_numbers_together(self):
        columns = [{**LEVEL, 'name': f'c{number}'} for number in range(200)]
        shape = [{'name': 'rows', 'type': 'table', 'columns': columns}]
        row = dict.fromkeys((column['name'] for column in columns), 0)
        with self.assertRaises(ShapeError):
            shapes.encode(shape, {'rows': [row] * 501}, max_rows=1000)


class AnswerTests(SimpleTestCase):
    SHAPE = [
        {'name': 'risk', 'type': 'number', 'min': 0, 'max': 0.1}, {'name': 'side', 'type': 'choice', 'choices': ['l', 'r']},
        {'name': 'order', 'type': 'table', 'columns': [
            {'name': 'position', 'type': 'whole', 'min': 1, 'max': 9}, {'name': 'chosen', 'type': 'yes_no'},
        ]},
    ]
    PARTS = [['order', [2, 2]], ['risk', [1]], ['side', [1]]]

    def test_the_answer_in_the_words_of_the_shape(self):
        # 0.1 is a little more as a float32. That is still the limit and not outside of it.
        answer = shapes.decode(self.SHAPE, self.PARTS, [1, 0, 2, 1, 0.10000000149011612, 1])
        self.assertEqual(json.loads(json.dumps(answer))['order'], [
            {'position': 1, 'chosen': False}, {'position': 2, 'chosen': True},
        ])
        self.assertEqual(answer['side'], 'r')

    def test_an_answer_that_does_not_fit_is_not_passed_on(self):
        good = [1, 0, 2, 1, 0.05, 1]
        for name, parts, numbers in (
            ('outside', self.PARTS, [1, 0, 2, 1, 0.2, 1]), ('not a whole number', self.PARTS, [1.5, 0, 2, 1, 0.05, 1]),
            ('no such word', self.PARTS, [1, 0, 2, 1, 0.05, 2]), ('nan', self.PARTS, [float('nan'), 0, 2, 1, 0.05, 1]),
            ('nan number', self.PARTS, [1, 0, 2, 1, float('nan'), 1]), ('short', self.PARTS, good[:-1]),
            ('long', self.PARTS, [*good, 1]), ('a field is missing', self.PARTS[:-1], good[:-1]),
            ('unknown field', [*self.PARTS, ['name', [1]]], [*good, 1]),
            ('other size', [['order', [1, 4]], *self.PARTS[1:]], good),
        ):
            with self.subTest(name), self.assertRaises(ShapeError):
                shapes.decode(self.SHAPE, parts, numbers)
