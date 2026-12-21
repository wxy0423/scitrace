"""Create an independent source ZIP with a verified SHA-256 file inventory."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
from zipfile import ZipFile, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
TOP = {'README.md', 'RUN_GUIDE.md', 'NOTICE.md', 'LICENSE', 'pyproject.toml',
       'requirements-lock.txt', 'start.ps1', '.env.example', '.gitignore'}
BLOCKED_PARTS = {'__pycache__', '.venv', '.pytest_cache', '.git', 'local', 'build', 'dist'}


def release_files():
    for path in sorted(ROOT.rglob('*')):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT)
        if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
            raise ValueError('Unexpected link inside release source: '+str(rel))
        if any(part in BLOCKED_PARTS or part.endswith('.egg-info') for part in rel.parts):
            continue
        if len(rel.parts) == 1:
            if path.name not in TOP:
                continue
        elif rel.parts[0] == 'reports':
            if rel.as_posix() != 'reports/migration_acceptance.json':
                continue
        elif rel.parts[0] not in {'src', 'tests', 'scripts', 'docs'}:
            continue
        if path.suffix.lower() in {'.sqlite3', '.sqlite', '.db', '.pyc', '.pdf', '.log'}:
            continue
        if path.suffix.lower() in {'.py', '.ps1', '.md', '.json', '.js', '.cjs', '.html', '.toml', '.txt'} or path.name == '.env.example':
            content = path.read_text(encoding='utf-8')
            # Reject plausible embedded provider keys. Do not print a match.
            if re.search(r'\bsk-[A-Za-z0-9_-]{24,}\b', content):
                raise ValueError('Possible embedded API credential in '+rel.as_posix())
        yield path, rel.as_posix()


def build(output):
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise FileExistsError('Preserve prior releases; choose a new output filename.')
    files = list(release_files())
    prefix = 'scitrace-langchain'
    entries = [{'path': rel, 'bytes': path.stat().st_size,
                'sha256': sha256(path.read_bytes()).hexdigest()} for path, rel in files]
    manifest = {'format': 'scitrace-source-release-v1', 'product': 'scitrace-langchain',
        'version': '0.1.0', 'files': entries,
        'excludes': ['private workspaces', 'API credentials', 'virtual environments',
            'local run logs and checkpoints', 'institutional SCIE/JCR exports', 'old framework snapshot'],
        'real_provider_acceptance': 'pending'}
    try:
        with ZipFile(output, 'x', compression=ZIP_DEFLATED, compresslevel=9) as zipfile:
            for path, rel in files:
                zipfile.write(path, prefix+'/'+rel)
            zipfile.writestr(prefix+'/SOURCE_MANIFEST.json', json.dumps(manifest, ensure_ascii=False, indent=2))
        with ZipFile(output) as zipfile:
            assert zipfile.testzip() is None
            for entry in entries:
                raw = zipfile.read(prefix+'/'+entry['path'])
                assert len(raw) == entry['bytes'] and sha256(raw).hexdigest() == entry['sha256']
    except Exception:
        # Delete only the incomplete archive created by this invocation.
        if output.is_file():
            output.unlink()
        raise
    digest = sha256(output.read_bytes()).hexdigest()
    output.with_suffix(output.suffix+'.sha256').write_text(digest+'  '+output.name+'\n', encoding='ascii')
    result = {'output': str(output), 'files': len(entries)+1, 'bytes': output.stat().st_size,
              'sha256': digest, 'integrity_verified': True}
    print(json.dumps(result, ensure_ascii=False))
    return result


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    build(p.parse_args().output)
