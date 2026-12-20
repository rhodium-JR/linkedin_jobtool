"""Strict, versioned response contracts for the established application stages."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
import re

from .ai_application_schemas import _SHAPES
from .ai_response import AIResponseError, parse_object
from .application_materials import MaterialRole, validated_text
from .application_prompts import PROMPT_CONTRACTS, OutputCategory
from .application_templates import _structure, _ARTICLE_SLOTS, _ASSET, _ENVIRONMENT, _COMPATIBLE
from .candidate_evidence import canonical_json, text_fingerprint

RESPONSE_CONTRACT_VERSION = 1
FALLBACK_VERSION = 1
_RESEARCH_STATUS = ['completed', 'insufficient_information', 'employer_not_identified', 'research_unavailable']


def _schema(value, key=''):
    if isinstance(value, dict):
        return {'type': 'object', 'properties': {k: _schema(v, k) for k, v in value.items()},
                'required': list(value), 'additionalProperties': False}
    if isinstance(value, list):
        return {'type': 'array', 'items': _schema(value[0]) if value else {'type': 'string'}}
    if type(value) is bool or key in {'employer_identified', 'employer_research_completed'}:
        return {'type': 'boolean'}
    if key == 'number_of_letters_analysed':
        return {'type': 'integer'}
    if key == 'employer_research_status':
        return {'type': 'string', 'enum': _RESEARCH_STATUS.copy()}
    if isinstance(value, str) and ' | ' in value:
        return {'type': 'string', 'enum': value.split(' | ')}
    if key.endswith('_version'):
        return {'type': 'string', 'enum': ['1.0']}
    return {'type': ['string', 'null']} if value is None else {'type': 'string'}


def response_format(stage: str) -> dict:
    if stage not in PROMPT_CONTRACTS:
        raise AIResponseError('Unknown application stage')
    if stage not in _SHAPES:
        return {'type': 'text'}
    return {'type': 'json_schema', 'name': f'application_{stage.lower()}_v{RESPONSE_CONTRACT_VERSION}',
            'strict': True, 'schema': _schema(_SHAPES[stage])}


def response_contract_hash(stage: str) -> str:
    return text_fingerprint(canonical_json({'version': RESPONSE_CONTRACT_VERSION, 'stage': stage,
                                            'format': response_format(stage)}))


def _check(schema, value):
    kind = schema['type']
    if kind == 'object':
        if not isinstance(value, dict) or set(value) != set(schema['required']):
            raise AIResponseError('Incorrect structured response fields')
        for k, item in value.items():
            _check(schema['properties'][k], item)
    elif kind == 'array':
        if not isinstance(value, list):
            raise AIResponseError('Expected response list')
        for item in value:
            _check(schema['items'], item)
    elif kind == 'boolean':
        if type(value) is not bool:
            raise AIResponseError('Expected response boolean')
    elif kind == 'integer':
        if type(value) is not int or value < 0:
            raise AIResponseError('Expected non-negative response integer')
    elif value is None and kind == ['string', 'null']:
        return
    elif (not isinstance(value, str) or not value.strip() or
          ('enum' in schema and value not in schema['enum'])):
        raise AIResponseError('Invalid response text or enumeration')
    else:
        validated_text(value)


def _source_ids(value, keys):
    if isinstance(value, dict):
        for k, v in value.items():
            if k in keys:
                yield from v
            else:
                yield from _source_ids(v, keys)
    elif isinstance(value, list):
        for item in value:
            yield from _source_ids(item, keys)


def _validate_json(stage, raw, snapshot, local):
    schema = response_format(stage)['schema']
    value = parse_object(raw, schema['required'])
    _check(schema, value)
    factual = snapshot.materials.for_roles(MaterialRole.MASTER_CV, MaterialRole.SUPPLEMENTARY, MaterialRole.VETTED_LETTER)
    factual_ids = {s.source_id for s in factual}
    if stage == 'P02':
        inventory = value['metadata']['source_documents']
        ids = [row['source_id'] for row in inventory]
        if len(ids) != len(set(ids)) or set(ids) != factual_ids:
            raise AIResponseError('Incorrect factual source inventory')
        for row in inventory:
            source = next(s for s in factual if s.source_id == row['source_id'])
            allowed = {MaterialRole.MASTER_CV: {'master_cv'}, MaterialRole.SUPPLEMENTARY: {'other', 'transferable_skills'},
                       MaterialRole.VETTED_LETTER: {'historical_cover_letter'}}[source.role]
            if row['source_type'] not in allowed:
                raise AIResponseError('Incorrect factual source type')
    if stage in {'P02', 'P03'} and not set(_source_ids(value, {'source_ids', 'evidence_source_ids'})) <= factual_ids:
        raise AIResponseError('Unknown factual source reference')
    if stage == 'P05':
        ids = value['metadata']['letters_analysed']
        allowed = set() if local else {s.source_id for s in snapshot.materials.for_roles(MaterialRole.STYLE)}
        if set(ids) != allowed or len(ids) != len(allowed) or value['metadata']['number_of_letters_analysed'] != len(ids):
            raise AIResponseError('Incorrect style reference inventory')
        if not set(_source_ids(value, {'source_ids'})) <= allowed:
            raise AIResponseError('Unknown style source reference')
    if stage == 'P06' and (value['metadata']['source_material_available'] != (not local) or
                           value['metadata']['updated_from_previous_profile']):
        raise AIResponseError('Incorrect feedback provenance')
    content = canonical_json(value)
    if local and content != fallback_content(stage):
        raise AIResponseError('Local profile does not match the deterministic fallback')
    return content


def _empty(shape, key=''):
    if isinstance(shape, dict):
        return {k: _empty(v, k) for k, v in shape.items()}
    if isinstance(shape, list):
        return []
    if key == 'number_of_letters_analysed':
        return 0
    if key == 'source_material_available':
        return False
    return shape


def fallback_content(stage):
    if stage not in {'P05', 'P06'}:
        raise AIResponseError('No local fallback for this stage')
    value = _empty(_SHAPES[stage])
    if stage == 'P05':
        value['writing_profile']['confidence_and_frequency']['limitations'] = ['No historical writing analysis performed.']
    else:
        value['general_preferences'] = []
        value['conflicts_or_uncertainties'] = ['No candidate feedback analysis performed.']
    return canonical_json(value)


# This is a conservative structural check, not a TeX security sandbox.
_UNSAFE = re.compile(r'\\(?:write(?:18)?|openin|openout|read|readline|input|include|usepackage|documentclass|'
                     r'catcode|csname|scantokens|directlua|special|immediate|def|gdef|edef|xdef|let|'
                     r'newcommand|renewcommand|providecommand|DeclareRobustCommand|loop|everyjob)\b')
_COMMAND = re.compile(r'\\[A-Za-z@]+\*?')


def _latex(stage, raw, snapshot):
    template = (snapshot.cv if stage == 'P04' else snapshot.annotated_letter if stage == 'P10' else snapshot.cover_template)
    if template is None or '```' in raw:
        raise AIResponseError('Unexpected LaTeX output or missing template')
    clean, cls, begin, end = _structure(raw)
    original, _, ob, oe = _structure(template.prepared_text)
    if cls != template.document_class or clean[:begin.start()].split() != original[:ob.start()].split():
        raise AIResponseError('LaTeX class or preamble changed')
    body, old = clean[begin.end():end.start()], original[ob.end():oe.start()]
    if not body.strip() or any(pattern.search(body) for _, pattern in _ARTICLE_SLOTS):
        raise AIResponseError('Empty document or unresolved template fields')
    if _ENVIRONMENT.findall(body) != _ENVIRONMENT.findall(old):
        raise AIResponseError('LaTeX environment structure changed')
    if Counter(_UNSAFE.findall(body)) - Counter(_UNSAFE.findall(old)):
        raise AIResponseError('Unexpected potentially unsafe LaTeX command')
    if Counter(_ASSET.findall(clean)) - Counter(_ASSET.findall(original)):
        raise AIResponseError('Unexpected LaTeX asset reference')
    # Keep existing formatting commands; allow a small prose-only vocabulary.
    allowed = set(_COMMAND.findall(old)) | {r'\textbf', r'\emph', r'\textit', r'\LaTeX', r'\TeX'}
    if stage == 'P04':
        allowed.add(r'\AI')
    if set(_COMMAND.findall(body)) - allowed:
        raise AIResponseError('Unexpected LaTeX command')
    findings = ['Structural validation only; factual accuracy and suitability require review.']
    if stage == 'P04':
        if not _COMPATIBLE.search(clean[:begin.start()]):
            raise AIResponseError('CV revision macro missing')
        markers = tuple(re.finditer(r'\\AI\b', body))
        if any(not re.match(r'\s*\{\s*[^}\s]', body[m.end():]) for m in markers):
            raise AIResponseError('Malformed CV revision marker')
        if body.split() != old.split() and len(markers) <= len(re.findall(r'\\AI\b', old)):
            raise AIResponseError('Changed CV lacks new marked revisions')
        structural = re.compile(r'\\(?:section|subsection|subsubsection|item|hspace|vspace|rule|newpage|pagebreak)\*?\b')
        if Counter(structural.findall(old)) - Counter(structural.findall(body)):
            raise AIResponseError('Required CV formatting structure removed')
        if body.split() != old.split():
            findings.append('Review original-text comments and all revision markings manually.')
    else:
        findings.append('Review addressee, salutation, sign-off and letter length manually.')
        # Count recognisable article letter prose only; unknown layouts stay advisory.
        prose = re.search(r'(?im)^\s*Dear[^\n]*\n(.*?)(?:^\s*Yours (?:faithfully|sincerely)\b)', body, re.S)
        if prose:
            count = len(re.findall(r"\b[\w]+(?:[-'][\w]+)*\b", _COMMAND.sub('', prose[1])))
            if not 300 <= count <= 400:
                findings.append(f'Approximate letter body: {count} words; P07 guidance is 300-400 words.')
        if stage == 'P10':
            findings.append('Review whether each editorial annotation has been resolved.')
    return tuple(findings)


@dataclass(frozen=True)
class ValidatedApplicationResponse:
    content: str = field(repr=False)
    findings: tuple[str, ...] = ()


def validate_response(stage, raw, snapshot, *, local=False):
    try:
        raw = validated_text(raw)
        if local and stage not in {'P05', 'P06'}:
            raise AIResponseError('Unexpected local stage response')
        if PROMPT_CONTRACTS[stage].output is OutputCategory.JSON_OBJECT:
            return ValidatedApplicationResponse(_validate_json(stage, raw, snapshot, local))
        return ValidatedApplicationResponse(raw, _latex(stage, raw, snapshot))
    except AIResponseError:
        raise
    except (ValueError, KeyError, TypeError, RecursionError):
        raise AIResponseError('Invalid application stage response') from None
