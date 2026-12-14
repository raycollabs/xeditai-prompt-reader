import json
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum


class Outcome(str, Enum):
    FOUND = 'found'
    EMPTY = 'empty'
    UNAVAILABLE = 'unavailable'
    DENIED = 'denied'
    INVALID = 'invalid'


@dataclass(frozen=True)
class Evidence:
    id: str
    source: str
    locator: str
    revision: str
    span: str
    language: str
    retrieved_at: datetime
    access: str
    effective_date: date | None = None
    title: str = ''
    fact_key: str | None = None
    fact_value: str | None = None


@dataclass(frozen=True)
class Result:
    outcome: Outcome
    evidence: tuple[Evidence, ...] = ()


@dataclass(frozen=True)
class SearchCall:
    query: str
    k: int
    language: str
    collection: str | None = None
    freshness_days: int | None = None


@dataclass(frozen=True)
class Profile:
    revision: str
    required: tuple[str, ...]
    collections: frozenset[str]
    system_model: str
    answer_model: str
    evidence_limit: int = 5

    def __post_init__(self):
        if (len(set(self.required)) != len(self.required) or set(self.required) - {'web', 'knowledge'} or
                not 1 <= self.evidence_limit <= 5 or not all((self.revision, self.system_model, self.answer_model))):
            raise ValueError('invalid_profile')


@dataclass(frozen=True)
class Request:
    id: str
    question: str
    language: str
    scope: str
    public_query: str | None = None
    as_of: date | None = None


@dataclass(frozen=True)
class Handoff:
    original: str
    profile_revision: str
    brief: str
    evidence: tuple[Evidence, ...]
    outcomes: tuple[tuple[str, Outcome], ...]


class InvalidCall(ValueError):
    pass


BRIEF_SCHEMA = {'type': 'object', 'properties': {'brief': {'type': 'string', 'maxLength': 500}},
                'required': ['brief'], 'additionalProperties': False}


def _unique_object(pairs):
    item = {}
    for key, value in pairs:
        if key in item:
            raise InvalidCall('duplicate_field')
        item[key] = value
    return item


def decode_object(raw):
    if not isinstance(raw, str) or len(raw) > 12000:
        raise InvalidCall('invalid_json')
    try:
        value = json.loads(raw, object_pairs_hook=_unique_object)
    except (json.JSONDecodeError, RecursionError) as exc:
        raise InvalidCall('invalid_json') from exc
    if not isinstance(value, dict):
        raise InvalidCall('invalid_object')
    return value


def validate_search(raw, source, profile, request):
    if source not in profile.required:
        raise PermissionError('source_not_enabled')
    result = decode_object(raw)
    required = {'query', 'k', 'language'}
    if source == 'knowledge':
        required.add('collection')
    optional = {'freshness_days'} if source == 'web' else set()
    if result.keys() - required - optional:
        raise InvalidCall('unknown_field')
    if required - result.keys():
        raise InvalidCall('missing_field')
    query, k, language = (result[field] for field in ('query', 'k', 'language'))
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 300:
        raise InvalidCall('invalid_query')
    query = query.strip()
    if type(k) is not int or not 1 <= k <= 5:
        raise InvalidCall('invalid_k')
    if language not in ('en', 'ko') or language != request.language:
        raise InvalidCall('invalid_language')
    if source == 'knowledge':
        collection = result['collection']
        if not isinstance(collection, str) or collection not in profile.collections:
            raise PermissionError('collection_denied')
        return SearchCall(query, k, language, collection=collection)
    if len(query.split()) > 75:
        raise InvalidCall('too_many_words')
    if request.public_query != query:
        raise PermissionError('web_egress_denied')
    freshness = result.get('freshness_days')
    if 'freshness_days' in result and (type(freshness) is not int or freshness not in (1, 7, 31, 365)):
        raise InvalidCall('invalid_freshness')
    return SearchCall(query, k, language, freshness_days=freshness)


def search_schema(source, profile, request):
    properties = {'query': {'type': 'string', 'minLength': 1, 'maxLength': 300},
                  'k': {'type': 'integer', 'minimum': 1, 'maximum': 5},
                  'language': {'enum': [request.language]}}
    required = list(properties)
    if source == 'knowledge':
        properties['collection'] = {'enum': sorted(profile.collections)}
        required.append('collection')
    else:
        properties['query']['enum'] = [request.public_query]
        properties['freshness_days'] = {'enum': [1, 7, 31, 365]}
    return {'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False}
