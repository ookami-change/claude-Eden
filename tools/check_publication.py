#!/usr/bin/env python3
"""Scan Git-selected text files without printing matched secret values.

This is a small supplemental guard, not a replacement for Gitleaks or review.
Run before adding files, again on the index, and once on the initial Git history.
"""
import argparse
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
BLOCKED_SUFFIXES = {'.raw', '.img', '.iso', '.qcow2', '.dmg', '.deb', '.zip', '.gz', '.xz', '.png', '.jpg', '.sqlite', '.db', '.pem', '.key', '.p12', '.log'}
# The Dock icon is the only image that belongs in this source release.
ALLOWED_IMAGES = {'src/macos/AppIcon.png'}
PATTERNS = {
    'personal_home_path': re.compile(r'/(?:Users|home)/(?!browser(?:/|\b)|runner(?:/|\b)|example(?:/|\b))[A-Za-z][\w.-]*/'),
    'private_key_material': re.compile(r'-----BEGIN (?:OPENSSH |RSA |EC |DSA )?PRIVATE KEY-----'),
    'github_token': re.compile(r'\bgh[pousr]_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}'),
    'aws_access_key': re.compile(r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b'),
    'authenticated_url': re.compile(r'https?://[^\s/@:]+:[^\s/@]+@'),
    'jwt': re.compile(r'\beyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{16,}'),
}


def scan_text(path, raw):
    findings = []
    if path in ALLOWED_IMAGES:
        return findings
    if Path(path).suffix.lower() in BLOCKED_SUFFIXES or any(x in Path(path).parts for x in ['.ssh', 'browser-profile', 'keyrings', 'local-secrets']):
        findings.append({'path': path, 'rule': 'private_or_binary_artifact'})
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        return findings + [{'path': path, 'rule': 'unexpected_binary'}]
    for name, pattern in PATTERNS.items():
        for match in pattern.finditer(text):
            findings.append({'path': path, 'rule': name, 'line': text.count('\n', 0, match.start()) + 1})
    return findings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--index', action='store_true', help='Scan the exact staged bytes instead of working-tree bytes')
    args = parser.parse_args()
    command = ['git', 'ls-files', '-z'] if args.index else ['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z']
    paths = sorted(set(x for x in subprocess.check_output(command, cwd=ROOT).decode().split('\0') if x))
    if not args.index:
        # A pending module deletion is still in the index, but has no working-tree bytes.
        deleted = set(subprocess.check_output(['git', 'ls-files', '--deleted', '-z'], cwd=ROOT).decode().split('\0'))
        paths = [name for name in paths if name not in deleted]
    findings = []
    for name in paths:
        p = ROOT / name
        if p.is_symlink():
            findings.append({'path': name, 'rule': 'symlink_not_allowed'})
            continue
        data = subprocess.check_output(['git', 'show', ':' + name], cwd=ROOT) if args.index else p.read_bytes()
        findings += scan_text(name, data)
    print(json.dumps({'files_scanned': len(paths), 'findings': findings, 'passed': not findings}, indent=2))
    raise SystemExit(1 if findings else 0)


if __name__ == '__main__':
    main()
