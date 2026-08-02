# Aegis Beta Demo Project

This intentionally small project contains no secrets and has no dependency on
the Aegis package. Its initial test passes:

```bash
python -m pytest -q test_calculator.py
```

Never run an apply demonstration against this checked-in directory. Copy it to a
temporary location first.

Suggested goal:

```text
Add subtraction and a status module, update tests, then remove the legacy module.
```

Expected result after reviewing and approving an appropriate proposal:

- Create `status.py` with the exact line `STATUS = "ready"`.
- Modify `calculator.py` by retaining `add()` and adding `subtract()`.
- Modify `test_calculator.py` to test `subtract()` and `STATUS`.
- Delete `legacy.py`.
- Run `python -m pytest -q test_calculator.py`; all tests should pass.

The checked-in project remains at the valid pre-change state. Deterministic
create/modify/delete behavior is exercised from temporary copies by
`tests/test_beta_acceptance.py`.
