#!/bin/sh
# Runs every automated check. OCR stress test is informational and slower (~2 min).
set -e
python tests/test_scenarios.py
python tests/test_robustness.py
python tests/test_llm_path.py
python tests/test_model_slips.py
if [ "$1" = "--ocr" ]; then python tests/ocr_stress.py; fi
echo "All tests passed."
