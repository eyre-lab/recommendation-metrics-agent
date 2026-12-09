# Contributing

Use Python 3.11+ and install `pip install -e '.[dev]'`. Run `python -m pytest` before submitting changes. Tests with injected candidates verify program behavior and must not be described as model accuracy.

New metrics must update the plan contract, semantic SQL policy, catalog knowledge and independently authored reference SQL/Python oracle cases. Do not derive expected results from the production SQL compiler.

Question families belong to one split only. Index only `eval/v2/train.json`; tune only on development questions. The sealed test runner records its first run and permits unchanged interruption resume. After viewing test failures, new improvements require a new benchmark version and must not overwrite the original test report.

Preserve failure traces, source hashes, model digest and denominator definitions. Never commit `db*.local.json`, raw MIND archives, virtual environments or local database files. MIND dataset use is governed by its research license. This repository does not publish user data or trained models.

For a source release, review and commit the public files, then run `python scripts/package_release.py`. The working tree must be clean. The script uses Git HEAD, refuses generated/private paths, and checks both the ZIP file list and Git blob bytes. It writes `dist/recscope-source.zip` with a separate SHA256 manifest. Do not add runtime logs or personal materials to Git to make a release check pass.
