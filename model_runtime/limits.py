"""Every limit of the runtime in one place. The site shows them and checks them too, but these ones decide."""

MODEL_BYTES = 50 * 1024 * 1024
HEADER_BYTES = 64 * 1024  # The JSON part of one message: names, shapes and limits. The numbers come after it.

# What a model file may contain. A small file can ask for much memory, so this is counted before it is opened.
NODES = 2_000
TENSORS = 2_000
DIMENSIONS = 6
NUMBERS_IN_A_TENSOR = MODEL_BYTES // 4
NAMES = 20_000  # All names together: of nodes, tensors, inputs and outputs.
NAME_LENGTH = 200
TEXT_LENGTH = 10_000
PORTS = 16  # Inputs or outputs of a model or of one node, and settings of one node.
SETTING_NUMBERS = 64
FIELDS = 200_000  # All parts of the file together.

# One call.
ROWS = 1_000
NUMBERS = 100_000  # Numbers in one input and in one output.
TIME_MS = 60_000
OPEN_TIME_MS = 20_000  # Looking at a file and loading it.
RECEIVE_SECONDS = 10  # How long a caller may take to send its message.

# The parts of ONNX that are allowed. The list is short on purpose. Adding one is a decision for a review.
# There is no Loop, Scan or If, nothing that reads a file and nothing that makes a big table from a small number.
OPERATORS = frozenset({
    'Abs', 'Add', 'Clip', 'Concat', 'Div', 'Exp', 'Gemm', 'Identity', 'Log', 'MatMul', 'Mul', 'Neg', 'Relu',
    'Sigmoid', 'Sign', 'Softmax', 'Sqrt', 'Sub', 'Tanh', 'Transpose',
})
FORMAT_VERSIONS = range(7, 11)  # The "ir_version" of the file.
OPERATOR_VERSIONS = range(13, 22)
