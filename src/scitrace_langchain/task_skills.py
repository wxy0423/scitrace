"""Versioned project task policies; no global Codex skill installation."""
from hashlib import sha256
from pathlib import Path


def load_skill(name):
    if name not in {'article-review','literature-discovery','evidence-matrix'}:raise ValueError('Unknown project task skill')
    text=(Path(__file__).parent/'skills'/name/'SKILL.md').read_text(encoding='utf-8')
    if len(text)>12000:raise ValueError('Task skill exceeds prompt bound')
    return {'name':name,'sha256':sha256(text.encode()).hexdigest(),'policy':text}
