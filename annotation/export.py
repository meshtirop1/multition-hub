"""
The final answers as a file for the client. docs/ANNOTATION.md describes each format.

Always one zip: the answers, and ``data-sheet.txt`` with what they are, how they were checked and what they cannot
say. Nothing in it names a person. Items with a known answer are written like items that a checker decided, which is
true, because a checker gave the answer. Nothing says that they were used to check the annotators.

Everything is written while it is read, so a large project does not need much memory.
"""

from __future__ import annotations

import csv
import gzip
import io
import json
import re
import shutil
import zipfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field

from django.utils import timezone

from annotation import quality
from annotation.guides import current_guide
from annotation.models import AnnotationProject, Batch, Item, LabelClass, LabelGuide, Result
from annotation.states import StepRefused
from multition.csv_cells import safe_cell

Kind, Format, Settled = AnnotationProject.Kind, Result.Format, Item.Settled
MAX_BYTES = 200 * 1024 * 1024
ROWS_AT_ONCE = 2000
HOW = {Settled.SINGLE: 'once', Settled.AGREED: 'agreed', Settled.CHECKER: 'checker', Settled.KNOWN: 'checker'}


def formats_for(kind: str) -> list[str]:
    """COCO and YOLO are made for boxes."""
    return [Format.COCO, Format.YOLO, Format.CSV] if kind == Kind.BOXES else [Format.CSV]


@dataclass(frozen=True)
class Row:
    number: int
    file: str
    sha256: str
    width: int
    height: int
    orientation: int
    how: str
    guide: int
    answer: dict


@dataclass
class Counts:
    """What the data sheet says, counted while the rows go by."""

    items: int = 0
    turned: int = 0
    how: Counter = field(default_factory=Counter)
    guides: Counter = field(default_factory=Counter)
    labels: Counter = field(default_factory=Counter)


def finished_items(result: Result):
    """Only finished batches. Items that were taken out have no final answer any more."""
    items = Item.objects.filter(
        project=result.project, status=Item.Status.DONE, batch__status=Batch.Status.DONE
    )
    return items.filter(batch=result.batch) if result.batch_id else items


def _rows(result: Result, counts: Counts) -> Iterator[Row]:
    values = finished_items(result).order_by('batch__number', 'source__name', 'pk').values_list(
        'source__name', 'source__sha256', 'width', 'height', 'source_orientation', 'settled', 'final_guide__version',
        'final_answer',
    )
    for number, (*facts, settled, guide, answer) in enumerate(values.iterator(chunk_size=ROWS_AT_ONCE), start=1):
        row = Row(number, *facts, HOW[settled], guide, answer)
        counts.items += 1
        counts.turned += row.orientation != 1
        counts.how[row.how] += 1
        counts.guides[row.guide] += 1
        counts.labels.update([box['label'] for box in answer['boxes']] if 'boxes' in answer else [answer['label']])
        yield row


def label_names(result: Result) -> dict[str, str]:
    """
    Code and name of every label an answer can have: those of the guide of today in its order, then older ones.

    A label that was renamed has its newest name.
    """
    used = set(finished_items(result).order_by().values_list('final_guide', flat=True).distinct())
    if guide := current_guide(result.project):
        used.add(guide.pk)
    rows = LabelClass.objects.filter(guide__in=used).order_by('-guide__version', 'position')
    names: dict[str, str] = {}
    for code, name in rows.values_list('code', 'name'):
        names.setdefault(code, name)
    return names


# ------------------------------------------------------------------------------ the formats


class Archive:
    """A zip in memory that refuses to grow without end."""

    def __init__(self):
        self.written = io.BytesIO()
        self.zip = zipfile.ZipFile(self.written, 'w', zipfile.ZIP_DEFLATED)

    def open(self, name: str):
        """One file in it. Only one can be open at a time."""
        info = zipfile.ZipInfo(name, date_time=timezone.localtime().timetuple()[:6])
        info.compress_type = zipfile.ZIP_DEFLATED
        return io.TextIOWrapper(self.zip.open(info, 'w', force_zip64=True), 'utf-8', newline='', write_through=True)

    def check(self) -> None:
        if self.written.tell() > MAX_BYTES:
            raise StepRefused('This file would be too large. Choose one batch.')

    def finish(self) -> bytes:
        self.zip.close()
        self.check()
        return self.written.getvalue()


def _table(out, header) -> csv.writer:
    writer = csv.writer(out, lineterminator='\r\n')
    writer.writerow(header)
    return writer


def write_csv(archive: Archive, rows: Iterator[Row], names: dict[str, str], *, kind: str) -> None:
    """One line for each item, or for each box. A picture without a box has one line with empty fields."""
    boxes, images = kind == Kind.BOXES, kind != Kind.TEXT_CLASS
    with archive.open('labels.csv') as out:
        table = _table(out, [
            'file', 'sha256', *(['width', 'height', 'orientation'] if images else []), 'label', 'label_code',
            *(['x', 'y', 'w', 'h'] if boxes else []), 'decided', 'guide_version',
        ])
        for row in rows:
            before = [safe_cell(row.file), row.sha256]
            if images:
                before += [row.width, row.height, row.orientation]
            after = [row.how, row.guide]
            if not boxes:
                code = row.answer['label']
                table.writerow([*before, safe_cell(names[code]), safe_cell(code), *after])
                continue
            for box in row.answer['boxes']:
                table.writerow([
                    *before, safe_cell(names[box['label']]), safe_cell(box['label']),
                    *(box[side] for side in 'xywh'), *after,
                ])
            if not row.answer['boxes']:
                table.writerow([*before, '', '', '', '', '', '', *after])
            archive.check()


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))


def write_coco(archive: Archive, rows: Iterator[Row], names: dict[str, str], *, about: str) -> None:
    """The boxes wait compressed in memory, because COCO wants all pictures before the first box."""
    numbers = {code: number for number, code in enumerate(names, start=1)}
    waiting, boxes = io.BytesIO(), 0
    with archive.open('annotations.json') as out:
        with gzip.open(waiting, 'wt', encoding='utf-8') as later:
            out.write(f'{{"info":{_json({"description": about})},"licenses":[],"images":[')
            for row in rows:
                out.write(',' * (row.number > 1) + _json({
                    'id': row.number, 'file_name': row.file, 'width': row.width, 'height': row.height,
                    'sha256': row.sha256, 'orientation': row.orientation, 'decided': row.how,
                    'guide_version': row.guide,
                }))
                for box in row.answer['boxes']:
                    boxes += 1
                    later.write(',' * (boxes > 1) + _json({
                        'id': boxes, 'image_id': row.number, 'category_id': numbers[box['label']],
                        'bbox': [box[side] for side in 'xywh'], 'area': box['w'] * box['h'], 'iscrowd': 0,
                    }))
                archive.check()
        out.write('],"annotations":[')
        waiting.seek(0)
        with gzip.open(waiting, 'rt', encoding='utf-8') as later:
            shutil.copyfileobj(later, out)
        out.write('],"categories":' + _json(
            [{'id': numbers[code], 'name': name, 'code': code} for code, name in names.items()]
        ) + '}')


def _once(name: str, used: set[str]) -> str:
    """
    The name of a label file. Two files of the client can have the same name, also when only the ending differs.

    A name never leads out of the folder in which somebody opens the zip.
    """
    base, number = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '_', name.rpartition('.')[0] or name).strip('. ') or 'item', 1
    stem = base
    while stem.casefold() in used:
        number += 1
        stem = f'{base}-{number}'
    used.add(stem.casefold())
    return stem


def write_yolo(archive: Archive, rows: Iterator[Row], names: dict[str, str]) -> None:
    """One text file for each picture, with the middle and the size of each box as parts of the picture."""
    numbers = {code: number for number, code in enumerate(names)}
    used: set[str] = set()
    pictures = io.StringIO(newline='')
    table = _table(
        pictures, ['file', 'label_file', 'sha256', 'width', 'height', 'orientation', 'decided', 'guide_version']
    )
    for row in rows:
        path = f'labels/{_once(row.file, used)}.txt'
        with archive.open(path) as out:
            for box in row.answer['boxes']:
                place = (
                    (box['x'] + box['w'] / 2) / row.width, (box['y'] + box['h'] / 2) / row.height,
                    box['w'] / row.width, box['h'] / row.height,
                )
                out.write(f'{numbers[box["label"]]} {" ".join(f"{part:.6f}" for part in place)}\n')
        table.writerow([
            safe_cell(row.file), path, row.sha256, row.width, row.height, row.orientation, row.how, row.guide,
        ])
        archive.check()
    with archive.open('images.csv') as out:
        out.write(pictures.getvalue())
    with archive.open('data.yaml') as out:
        # A name in JSON is a name in YAML, so no name can add a line of its own.
        out.write(f'nc: {len(names)}\nnames:\n')
        out.writelines(f'  {numbers[code]}: {_json(name)}\n' for code, name in names.items())


# ------------------------------------------------------------------------------ the data sheet


def _agreement(numbers: dict) -> str:
    if not numbers['items']:
        return 'No item was labelled by two people, so there is no number for it.'
    score = 'cannot be calculated' if numbers['score'] is None else f'{numbers["score"]:.2f}'
    what = "Fleiss' kappa" if numbers['method'] == 'kappa' else 'F1 of matched boxes'
    return (
        f'{what} {score}, from {numbers["items"]} items that two people labelled before anybody checked them. '
        f'In {numbers["same"]} of them both gave the same answer. 1 is perfect.'
    )


def data_sheet(result: Result, counts: Counts, names: dict[str, str]) -> str:
    project = result.project
    boxes, images = project.kind == Kind.BOXES, project.shows_images
    batches = {'item__batch': result.batch} if result.batch_id else {
        'item__project': project, 'item__batch__status': Batch.Status.DONE
    }
    out = Item.objects.filter(project=project, status__in=(Item.Status.WITHDRAWN, Item.Status.REFUSED))
    left_out = (
        out.filter(batch=result.batch) if result.batch_id else out.filter(batch__status=Batch.Status.DONE)
    ).count()
    guides = LabelGuide.objects.filter(project=project, version__in=counts.guides).order_by('version')
    clinician = ' (a clinician)' if project.needs_clinician else ''
    lines = [
        'DATA SHEET', '',
        f'Project: {project.name}', f'Reference: {project.engagement.request.reference}',
        f'What was labelled: {project.get_kind_display()}',
        f'Part: {f"batch {result.batch.number}" if result.batch_id else "all finished batches"}',
        f'Made on: {timezone.localdate().isoformat()}', '',
        'HOW MANY',
        f'Items with a final answer: {counts.items}',
        f'Items that were taken out or could not be used: {left_out}. They are not in this file.', '',
        'LABELS (name, code, how often)',
        *(f'- {name}, {code}, {counts.labels[code]}' for code, name in names.items()), '',
        'LABEL GUIDE',
        *(
            f'- Version {guide.version}, agreed on {timezone.localdate(guide.agreed_at).isoformat()}: '
            f'{counts.guides[guide.version]} items' for guide in guides
        ), '',
        'HOW EACH ANSWER WAS DECIDED (the word in the column or field "decided")',
        f'- agreed: two people gave the same answer without seeing each other: {counts.how["agreed"]}',
        f'- once: one person labelled it: {counts.how["once"]}',
        f'- checker: a checker{clinician} gave the final answer: {counts.how["checker"]}', '',
        'AGREEMENT BETWEEN TWO PEOPLE', _agreement(quality.agreement_of(project, **batches)), '',
        'HOW THE WORK WAS CHECKED',
        'Everybody passed a test before the work, and the quality was followed during the work.', '',
        'LIMITS',
        '- Labels are the judgement of people. They follow the label guide and are not free of mistakes.',
    ]
    if boxes:
        lines += [
            '- Boxes are whole pixels, counted from the top left corner. Two boxes count as the same when they '
            'overlap by at least half and have the same label. The final box is then the average.',
        ]
    if images:
        lines += [
            f'- {counts.turned} pictures were stored turned by the camera (EXIF orientation other than 1). Width, '
            'height and boxes are for the picture the right way up.',
        ]
    lines += [
        '- Match the items by "sha256", the fingerprint of the file you sent, when two files have the same name.',
        '- In CSV files a text that a spreadsheet would run as a formula begins with an apostrophe.',
        '- Masks (DICOM-SEG) and video are not part of this format.',
    ]
    return '\n'.join(lines) + '\n'


# ------------------------------------------------------------------------------ all together


def build(result: Result) -> tuple[bytes, int]:
    """The zip and the number of items in it. ``StepRefused`` when there is nothing to write, or too much."""
    names, counts, archive = label_names(result), Counts(), Archive()
    rows = _rows(result, counts)
    if result.format == Format.COCO:
        write_coco(archive, rows, names, about=f'{result.project.name}, result {result.number}')
    elif result.format == Format.YOLO:
        write_yolo(archive, rows, names)
    else:
        write_csv(archive, rows, names, kind=result.project.kind)
    if not counts.items:
        raise StepRefused('There is no finished item to write.')
    with archive.open('data-sheet.txt') as out:
        out.write(data_sheet(result, counts, names))
    return archive.finish(), counts.items
