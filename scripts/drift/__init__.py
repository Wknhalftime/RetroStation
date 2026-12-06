"""The drift checker: deterministic checks that agreed rulings and SPECs still match the code.

Decision J30 of the JEV routing study (docs/research/jev-routing/). Every check here reads; none
writes, calls a model or blocks. The command is ``scripts/drift_check.py``; the doc is
``docs/drift-check.md``.
"""
