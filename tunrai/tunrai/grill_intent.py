"""Sample: Detect "Build a trading app." Return the grill stance with the design tree. The user words stay first. A screen request returns None."""
import hashlib
import json
import os
import re
from pathlib import Path
from tunrai.db import env_get

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / 'design/prompt/grill/catalog.json'
KIND = 'grill'


class GrillCatalogError(ValueError):
    """Sample: Change one word in catalog.json. Load it. Raise this error that names the digest."""


def catalog_digest(catalog):
    # Sample: Hash the catalog without its digest field. The same data always gives the same 64 hex characters.
    body = {key: value for key, value in catalog.items() if key != 'digest'}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def load_catalog(path=None):
    # Sample: Read catalog.json. Check its digest. A changed file raises GrillCatalogError.
    catalog = json.loads(Path(path or CATALOG_PATH).read_text(encoding='utf-8'))
    if catalog.get('digest') != catalog_digest(catalog):
        raise GrillCatalogError('Grill catalog digest differs: ' + str(catalog.get('digest')))
    return catalog


def enabled(environ=None):
    # Sample: TUNRAI_ENHANCE=0 returns False. An unset variable returns True.
    return env_get((os.environ if environ is None else environ), 'TUNRAI_ENHANCE', '1') != '0'


def words(text):
    # Sample: "Build a Trading-app" returns build, a, trading, app.
    return re.findall(r'[a-z0-9]+', text.lower())


def has_term(tokens, terms):
    # Sample: Terms [grill me] match the words of "please grill me on x". Terms [app] do not match apple.
    spaced = ' ' + ' '.join(tokens) + ' '
    return any(' ' + ' '.join(words(term)) + ' ' in spaced for term in terms)


def detect(request, catalog=None, environ=None):
    # Sample: "Build a trading app" returns kind grill. "Build a trade blotter screen" returns None. "Build a trading app, no grill" returns None. "grill me on a plan" returns kind grill.
    if not enabled(environ) or not isinstance(request, str) or not request.strip():
        return None
    catalog = catalog or load_catalog()
    rules = catalog['rules']
    tokens = words(request)
    if has_term(tokens, rules['optOutPhrases']):
        return None
    if has_term(tokens, rules['explicitPhrases']) or '/grill' in request.lower():
        return {'kind': KIND, 'explicit': True}
    if len(tokens) >= rules['maxWordsForImplicit']:
        return None
    if not has_term(tokens, rules['buildVerbs']) or not has_term(tokens, rules['productNouns']):
        return None
    if has_term(tokens, rules['screenNouns']) or has_term(tokens, rules['specWords']):
        return None
    return {'kind': KIND, 'explicit': False}


def compose(request, detection, catalog=None):
    # Sample: Compose the request first. Then the stance lines, then each tree branch with its recommended answer, then the instructions.
    catalog = catalog or load_catalog()
    lines = [request, '', '--- Tunrai planning stance (kind: ' + KIND + ') ---']
    lines += catalog['stance']
    lines.append('Design tree to start from:')
    for number, branch in enumerate(catalog['tree'], 1):
        lines.append(str(number) + '. ' + branch['title'] + '. Recommended: ' + branch['recommended'])
    lines += catalog['instructions']
    return '\n'.join(lines) + '\n'


def enhance(request, environ=None):
    # Sample: Return None for a code question. Return text, kind and the digest of the text for a loose product idea.
    catalog = load_catalog()
    detection = detect(request, catalog, environ)
    if detection is None:
        return None
    text = compose(request, detection, catalog)
    return {'text': text, 'kind': KIND, 'explicit': detection['explicit'], 'catalogDigest': catalog['digest'],
            'enhancedDigest': hashlib.sha256(text.encode('utf-8')).hexdigest()}
