"""
Runs one ONNX model at a time, in a place without internet, database or secrets.

This package knows nothing of the website: it imports no Django and reads no settings of the site. The site
imports only ``limits`` and ``wire`` from here, which need nothing but Python.
"""
