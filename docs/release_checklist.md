# Release Checklist

Before publishing:

```bash
python -m compileall -q .
python smoke_test.py
python -m unittest discover -s . -p "test*.py"
```

Check that the repository does not include:

- `__pycache__/`
- `*.pyc`
- `.pytest_cache/`
- `.mypy_cache/`
- `.coverage`
- `state/`
- `thrift.sqlite`
- `economy.jsonl`
- `economy.archive.jsonl`
- local workspace test files

Update:

- `README.md`
- `CHANGELOG.md`
- `pyproject.toml` version
- `server.py` `SERVER_VERSION`
