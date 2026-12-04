"""Write the pre-invoice text (with a valid synthetic IBAN) used by tests/ui_test.js.  Usage: python tests/make_ui_doc.py out.txt"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_flow import sample_text
open(sys.argv[1], "w", encoding="utf-8").write(sample_text())
