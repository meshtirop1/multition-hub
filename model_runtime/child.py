"""
The process that holds the model. It talks only to its parent, over its own input and output.

It is replaced after a time limit, after a crash and after each look at a new file. Its answers use a closed list
of error words. The texts of the libraries stay here, because they can quote a file or an input.
"""

from __future__ import annotations

import os
import sys
import time

from model_runtime import limits, wire


def main() -> None:
    questions = os.fdopen(os.dup(0), 'rb')
    answers = os.fdopen(os.dup(1), 'wb')
    # Whatever a library prints must not end up between the answers.
    nothing = os.open(os.devnull, os.O_RDWR)
    for descriptor in (0, 1, 2):
        os.dup2(nothing, descriptor)
    _be_the_first_to_go()

    holder = Holder()
    _send(answers, {'ready': True})
    while True:
        try:
            question, payload = wire.read(wire.from_file(questions))
        except EOFError:
            return
        _send(answers, *holder.answer(question, payload))


class Holder:
    def __init__(self):
        # Imported here, so that the parent never loads these libraries.
        import onnxruntime

        from model_runtime import model

        self.library, self.onnxruntime = model, onnxruntime
        self.sha256 = self.session = self.contents = None

    def answer(self, question: dict, payload: bytes) -> tuple[dict, bytes]:
        started = time.perf_counter()
        try:
            answer, data = getattr(self, f'do_{question.get("do")}')(question, payload)
        except self.library.Refused as refusal:
            answer, data = {'error': 'refused', 'text': str(refusal)}, b''
        except self.library.InputRefused:
            answer, data = {'error': 'input_refused'}, b''
        except MemoryError:
            answer, data = {'error': 'memory_limit'}, b''
        except Exception:  # noqa: BLE001 - See the top of this file.
            answer, data = {'error': 'failed'}, b''
        return {**answer, 'ms': round((time.perf_counter() - started) * 1000, 1)}, data

    def do_about(self, question, payload):
        return {'library': f'ONNX Runtime {self.onnxruntime.__version__}'}, b''

    def do_inspect(self, question, payload):
        session, contents = self.library.open_model(payload, question['sha256'])
        self.library.compare(contents, question['declared'])
        self.library.try_out(session, contents, min(int(question['max_rows']), limits.ROWS))
        found = {'operators': contents.operators, 'steps': contents.nodes, 'tables': contents.tensors}
        return {**self.do_about(question, b'')[0], 'sha256': question['sha256'], 'found': found}, b''

    def do_load(self, question, payload):
        self.sha256 = self.session = self.contents = None  # Never two models at the same time.
        self.session, self.contents = self.library.open_model(payload, question['sha256'])
        self.sha256 = question['sha256']
        return {'sha256': self.sha256}, b''

    def do_run(self, question, payload):
        if self.sha256 is None or question['sha256'] != self.sha256:
            return {'error': 'not_loaded'}, b''
        inputs = self.library.read_inputs(self.contents, question['inputs'], payload, question['max_rows'])
        shapes, data = self.library.run(self.session, self.contents, inputs)
        return {'sha256': self.sha256, 'outputs': shapes}, data


def _send(stream, message: dict, payload: bytes = b'') -> None:
    stream.write(wire.pack(message, payload))
    stream.flush()


def _be_the_first_to_go() -> None:
    """When the memory of the unit is used up, the kernel ends this process and not the parent."""
    try:
        with open('/proc/self/oom_score_adj', 'w') as setting:
            setting.write('1000')
    except OSError:
        pass  # Not on Linux.


if __name__ == '__main__':
    sys.exit(main())
