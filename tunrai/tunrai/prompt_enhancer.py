"""Sample: Enhance "Let a trader book a trade. If it is sent twice, count it once." Check the currency question and no stage template. Pass answers True. Check four stage templates and a record."""
import hashlib
import json
import math
import re
from pathlib import Path

from psycopg.types.json import Jsonb

from . import compare_intent, grill_intent, theme_intent
from .prompt_quality import score_prompt
from .db import ROOT, transaction
from .intake_guidance import intake_guidance
from .plans_dir import plans_dir

STAGES = ('DESIGN', 'PLAN', 'IMPLEMENTATION', 'TESTS')
SHAPE_STAGES = {
    'interview': (), 'spec': ('DESIGN', 'PLAN'), 'implement': ('IMPLEMENTATION', 'TESTS'),
    'review': (), 'research': (), 'build': STAGES, 'unclassified': (),
    'comparative-research': (), 'ui-theme': (), 'grill': (),
}
TASK_KINDS = ('fix', 'review', 'research', 'one-shot')
TASK_CATALOG = ROOT / 'design/prompt/tasks/catalog.json'
FAMILY_PROMPTS = {
    'rules': ('Rewrite the enhanced request more clearly. Keep the first lines exactly as given, keep every selected section and every question, '
              'and add no file names, table names or module names.'),
    'reasoning': ('Rewrite the enhanced request more clearly. Keep the first lines exactly as given and keep every selected section. '
                  'Return only the revised request.'),
    'tool-worker': ('Rewrite the enhanced request more clearly. Keep the first lines exactly as given and keep every selected section. '
                    'The task is complete only after you write the declared file.'),
}
REQUIRED_FACTS = ('fill every section of the template', 'name the concepts you used', "cite the user's words",
                  "keep the user's words", 'ask about missing details instead of guessing', 'do not claim tests you did not run',
                  'build only what the request asks for', 'offer unrequested details as next steps')
DEFAULT_MANIFESTS = (plans_dir() / 'app-benchmark-drafts/trade-pilot-manifest.json',
                     plans_dir() / 'app-benchmark-drafts/xeditai-manifest.json')
SEED_DIRECTORY = ROOT / 'design/prompt'
MIN_MATCHED = 3
SCORE_WORDS = 8
MIN_COVERAGE = 0.3
MAX_QUESTIONS = 8
MAX_CONCEPTS = 8
MIN_CONCEPTS = 4
HISTORY_TOKENS = 800
HISTORY_SEARCHES = 12
MODEL_CALLS = 2
MODEL_COST_CAP = 5.0
INPUT_RATE = 2.0 / 1_000_000
OUTPUT_RATE = 10.0 / 1_000_000
STOP_WORDS = frozenset('a an and are as at be by for from has have if in is it its of on or that the then there this to was were will with'.split())
UNCLASSIFIED = 'unclassified'
ARCHITECTURE_TOPICS = {
    'architecture.business-boundaries.default': r'\b(?:design|architecture|plan|build)\b.*\b(?:app|application|service|workflow)\b',
    'architecture.runtime-controls.default': r'\b(?:queue|workers?|scheduler|long[- ]running|backpressure)\b',
    'architecture.data-access-paths.default': r'\b(?:blobs?|file transfer|cached totals|search|proximity|prefetch)\b',
    'trading.reporting.eod.star-default': (
        r'\b(?:dashboards?|reporting|superset|clickhouse)\b|'
        r'\b(?:internal|financial|scheduled|trade|end.of.day) reports?\b|'
        r'\b(?:build|design|generate|schedule|publish|automate) (?:an? |the )?reports?\b'
    ),
}


class BlindCheckError(ValueError):
    pass


class SkillError(ValueError):
    pass


def digest_text(text):
    # Sample: Hash the text "abc". Return ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad.
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def stem(word):
    # Sample: Return book for books, count for counted and count for counting.
    word = word.lower()
    for suffix in ('ing', 'ed', 'es', 's'):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[:-len(suffix)]
    return word


def lexemes(text):
    # Sample: Return the stems book, trade and twice for "Book a trade twice." and drop the word a.
    return {stem(word) for word in re.findall(r'[A-Za-z0-9]+', text) if word.lower() not in STOP_WORDS and len(word) > 1}


def audit_skill(skill, facts=REQUIRED_FACTS):
    # Sample: Skill SK-DESIGN lacks "fill every section of the template". Refuse and name that fact. A skill with all 6 facts passes.
    lower = ' '.join(skill.get('prompt_text', '').lower().split())
    missing = [fact for fact in facts if fact not in lower]
    if missing:
        raise SkillError('Skill {} lacks required fact: {}'.format(skill.get('skill_key'), '; '.join(missing)))


def terms_for(path):
    # Sample: Read manifest M-1 with booking.go. Return the file, stem and table term sets of that manifest.
    from tools.app_benchmark import baseline_terms, read_manifest
    manifest = read_manifest(path)
    try:
        return baseline_terms(manifest)
    except OSError:
        slim = dict(manifest, files=[item for item in manifest['files'] if not item['path'].lower().endswith('.sql')])
        return baseline_terms(slim)


def blind_findings(text, term_sets):
    # Sample: Check "Extend internal/service/booking.go" against a manifest with booking.go. Return file and path findings. Check "book once" and return none.
    from tools.app_benchmark import blind_violations
    found = []
    for terms in term_sets:
        found += blind_violations(text, terms)
    return sorted(set(found))


def load_manifest_terms(paths=DEFAULT_MANIFESTS):
    # Sample: Give two manifest paths and one missing file. Return one term set and skip the missing file.
    return [terms_for(path) for path in paths if Path(path).is_file()]


def stage_order(selected, links):
    # Sample: Concepts exactly-once and idempotency-key with exactly-once REQUIRES idempotency-key. Return idempotency-key first.
    keys = sorted(selected)
    needs = {key: {to for source, to, relation in links if source == key and relation == 'REQUIRES' and to in selected} for key in keys}
    ordered, placed = [], set()
    while len(ordered) < len(keys):
        ready = [key for key in keys if key not in placed and needs[key] <= placed]
        if not ready:
            ready = [key for key in keys if key not in placed][:1]
        ordered.append(ready[0])
        placed.add(ready[0])
    return ordered


def session_enabled():
    # Sample: Settings record {"enabled": false}. Return False. Settings that cannot be read. Return False.
    try:
        from .session_settings import load_session_settings
        return bool(load_session_settings().enabled)
    except Exception:
        return False


def architecture_guidance(view, request, added):
    # Sample: Read a dashboard request with two copies of policy P1. Return one rule and one digest.
    applicable = {key for key, condition in ARCHITECTURE_TOPICS.items()
                  if re.search(condition, request, re.I | re.S)}
    rules, references, seen = [], [], {}
    rendered = ' '.join(added.casefold().split())
    for policy in (view or {}).get('policies', ()):
        identity = policy['policyId']
        if identity not in applicable:
            continue
        rule, checksum = policy['rule'], policy['digest']
        if identity in seen:
            if seen[identity] != (rule, checksum):
                raise ValueError('Architecture policy differs for ' + identity)
            continue
        seen[identity] = (rule, checksum)
        normalized = ' '.join(rule.casefold().split())
        if normalized and normalized not in rendered:
            rules.append(rule)
            references.append({'policyId': identity, 'digest': checksum})
            rendered += ' ' + normalized
    return rules, references


def task_digest(catalog):
    # Sample: Hash the task catalog without its digest field. Return 64 hex characters. The same data always gives the same value.
    body = {key: value for key, value in catalog.items() if key != 'digest'}
    return hashlib.sha256(json.dumps(body, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def load_tasks(path=TASK_CATALOG):
    # Sample: Read design/prompt/tasks/catalog.json. Check its digest. Return the four task types. A changed file raises ValueError naming the digest.
    catalog = json.loads(Path(path).read_text(encoding='utf-8'))
    if catalog.get('digest') != task_digest(catalog):
        raise ValueError('Task catalog digest differs: ' + str(catalog.get('digest')))
    return catalog


def match_task(request, catalog=None):
    # Sample: "review this diff for a double charge" returns kind review. "book a trade twice" returns None.
    catalog = catalog or load_tasks()
    for item in catalog['types']:
        if re.search(item['pattern'], request, re.I):
            return item
    return None


def theme_only(request):
    # Sample: "Build a trade blotter screen" returns True. "Populate the test app" returns False.
    return re.search(r'\b(?:screen|page|dashboard|blotter|form)\b', request, re.I) is not None


def choose_shape(request, kind, questions, answers):
    # Sample: "fix the double book in booking" returns implement. "Design booking so a retry counts once." returns spec. An open trade booking with no answers returns interview.
    if kind in ('comparative-research', 'ui-theme', 'grill'):
        return kind
    if kind == UNCLASSIFIED:
        return 'unclassified'
    if re.search(r'\b(?:fix|bug)\b', request, re.I) or kind in ('fix', 'one-shot'):
        return 'implement'
    if re.search(r'\b(?:design|plan)\b', request, re.I):
        return 'spec'
    if kind in ('review', 'research'):
        return kind
    if questions and answers is None:
        return 'interview'
    return 'build'


class SeedKnowledge:
    def __init__(self, directory=SEED_DIRECTORY):
        # Sample: Read the six seed files of design/prompt. Hold 9 kinds, their concepts, checklists, templates and skills in memory.
        directory = Path(directory)

        def read(name, key):
            return json.loads((directory / name).read_text(encoding='utf-8'))[key]
        self.kind_rows = {item['kind_key']: item for item in read('kinds.json', 'kinds')}
        self.concept_rows = {item['concept_key']: dict(item, digest=digest_text(item['name'] + '\n' + item['definition']))
                             for item in read('concepts.json', 'concepts')}
        self.item_rows = [dict(item, digest=digest_text(item['item_text'] + '\n' + item['question_text']), weight=item.get('weight', 1), item_kind=item.get('item_kind', 'ASK'))
                          for item in read('checklists.json', 'items')]
        self.template_rows = [dict(item, digest=digest_text(item['body'] + '\n' + '\n'.join(item['required_sections'])))
                              for item in read('templates.json', 'templates')]
        self.skill_rows = [dict(item, digest=digest_text(item['prompt_text'])) for item in read('skills.json', 'skills')]

    def kinds(self, only=None):
        # Sample: List 9 kind keys. With only=[idempotent-command] list 1.
        return [key for key in sorted(self.kind_rows) if only is None or key in only]

    def rank(self, request, only=None):
        # Sample: Rank "book a trade once even if resent". Return idempotent-command first. A stem in every kind weighs 0. A stem in one kind weighs most.
        wanted = lexemes(request)
        vocabulary = {}
        for kind in self.kinds():
            words = set()
            for concept in self.concept_rows.values():
                if kind in concept['kind_keys']:
                    words |= lexemes(concept['name'] + ' ' + concept['definition'])
            for item in self.item_rows:
                if item['kind_key'] == kind and item['item_kind'] == 'ASK':
                    words |= lexemes(item['item_text'])
            vocabulary[kind] = words
        scores = []
        for kind in self.kinds(only):
            hit = vocabulary[kind] & wanted
            if hit:
                weight = sum(math.log(len(vocabulary) / sum(word in words for words in vocabulary.values())) for word in hit)
                scores.append({'kind': kind, 'matched': len(hit), 'total': len(wanted), 'weight': round(weight, 6)})
        return sorted(scores, key=lambda row: (-row['weight'], -row['matched'], row['kind']))

    def concepts(self, kind, request):
        # Sample: Read the concepts of idempotent-command. Return each with the count of request stems it shares.
        wanted = lexemes(request)
        return [{'concept_key': row['concept_key'], 'name': row['name'], 'definition': row['definition'], 'digest': row['digest'],
                 'hits': len(lexemes(row['name'] + ' ' + row['definition']) & wanted)}
                for row in self.concept_rows.values() if kind in row['kind_keys']]

    def links(self, keys):
        # Sample: Read the links among two concepts. Return (exactly-once, idempotency-key, REQUIRES).
        found = []
        for key in keys:
            for link in self.concept_rows[key].get('links', []):
                if link['to'] in keys:
                    found.append((key, link['to'], link['relation']))
        return found

    def checklist(self, kind):
        # Sample: Read the 8 checklist items of idempotent-command. Return them with their weights.
        return [row for row in self.item_rows if row['kind_key'] == kind]

    def templates(self, kind):
        # Sample: Read the templates of idempotent-command. Return four, one for each stage.
        return {row['stage']: row for row in self.template_rows if row['kind_key'] == kind}

    def skills(self, kind):
        # Sample: Read the skills of idempotent-command. Return four. For kind None return the general skill.
        return {row['stage']: row for row in self.skill_rows if row.get('kind_key') == kind}

    def wins(self, kind, shape):
        # Sample: Read passing runs for idempotent-command and build from the seed files. Return no rows.
        return []


class DbKnowledge:
    def __init__(self, database='tunrai_local', role='tunrai_runtime'):
        # Sample: Open a reader on tunrai_test as tunrai_runtime. Read the published views only.
        self.database, self.role = database, role

    def _rows(self, query, args=()):
        with transaction(self.role, self.database) as db:
            return db.execute(query, args).fetchall()

    def kinds(self, only=None):
        # Sample: List the published kind keys. With only=[idempotent-command] list 1.
        rows = self._rows('SELECT kind_key FROM tunrai_prompt.published_kind ORDER BY kind_key')
        return [row['kind_key'] for row in rows if only is None or row['kind_key'] in only]

    def rank(self, request, only=None):
        # Sample: Rank "book a trade once even if resent" with PostgreSQL full-text stems. Return idempotent-command first. A stem in every kind weighs 0.
        rows = self._rows(
            "WITH q AS (SELECT tsvector_to_array(to_tsvector('english', %s)) AS lex),"
            " docs AS (SELECT unnest(kind_keys) AS kind_key, search FROM tunrai_prompt.published_concept"
            "          UNION ALL SELECT kind_key, search FROM tunrai_prompt.published_checklist WHERE item_kind = 'ASK'),"
            " words AS (SELECT DISTINCT d.kind_key, w AS word FROM docs d JOIN tunrai_prompt.published_kind k USING(kind_key),"
            "           unnest(tsvector_to_array(d.search)) w),"
            " idf AS (SELECT word, ln((SELECT count(*) FROM tunrai_prompt.published_kind)::float8 / count(*)) AS weight FROM words GROUP BY word),"
            " hits AS (SELECT w.kind_key, w.word, i.weight FROM words w JOIN idf i USING(word) CROSS JOIN q WHERE w.word = ANY(q.lex))"
            " SELECT kind_key, count(*) AS matched, round(sum(weight)::numeric, 6)::float8 AS weight, (SELECT cardinality(lex) FROM q) AS total"
            " FROM hits GROUP BY kind_key ORDER BY weight DESC, matched DESC, kind_key", (request,))
        return [{'kind': row['kind_key'], 'matched': row['matched'], 'total': row['total'], 'weight': row['weight']}
                for row in rows if only is None or row['kind_key'] in only]

    def concepts(self, kind, request):
        # Sample: Read the published concepts of idempotent-command with the count of request stems each shares.
        rows = self._rows(
            "SELECT concept_key, name, definition, digest, cardinality(ARRAY(SELECT unnest(tsvector_to_array(search))"
            " INTERSECT SELECT unnest(tsvector_to_array(to_tsvector('english', %s))))) AS hits"
            " FROM tunrai_prompt.published_concept WHERE %s = ANY(kind_keys) ORDER BY concept_key", (request, kind))
        return [dict(row) for row in rows]

    def links(self, keys):
        # Sample: Read the published links among two concepts. Return (exactly-once, idempotency-key, REQUIRES).
        rows = self._rows('SELECT from_concept, to_concept, relation FROM tunrai_prompt.published_link '
                          'WHERE from_concept = ANY(%s) AND to_concept = ANY(%s) ORDER BY link_id', (list(keys), list(keys)))
        return [(row['from_concept'], row['to_concept'], row['relation']) for row in rows]

    def checklist(self, kind):
        # Sample: Read the published checklist items of idempotent-command.
        return [dict(row) for row in self._rows(
            'SELECT item_key, item_text, question_text, answer_terms, weight, item_kind, digest FROM tunrai_prompt.published_checklist '
            'WHERE kind_key=%s ORDER BY item_key', (kind,))]

    def templates(self, kind):
        # Sample: Read the published templates of idempotent-command. Return one for each stage found.
        return {row['stage']: dict(row) for row in self._rows(
            'SELECT template_key, stage, body, required_sections, digest FROM tunrai_prompt.published_template WHERE kind_key=%s', (kind,))}

    def skills(self, kind):
        # Sample: Read the published skills of idempotent-command. For kind None read the general skill.
        rows = self._rows('SELECT skill_key, stage, prompt_text, required_facts, digest FROM tunrai_prompt.published_skill '
                          'WHERE kind_key IS NOT DISTINCT FROM %s', (kind,))
        return {row['stage']: dict(row) for row in rows}

    def wins(self, kind, shape):
        # Sample: One passing booking row with reward 1.5 and failed 0. Return its enhanced text. A failed row returns nothing.
        from psycopg import Error as DatabaseError
        try:
            rows = self._rows('SELECT enhanced_text FROM tunrai_prompt.published_win WHERE kind_key=%s AND shape=%s '
                              'ORDER BY created_at DESC LIMIT 2', (kind, shape))
        except DatabaseError:
            return []
        return [row['enhanced_text'] for row in rows]


class DbRecorder:
    def __init__(self, database='tunrai_local', role='tunrai_evaluator'):
        # Sample: Open a writer on tunrai_test as tunrai_evaluator.
        self.database, self.role = database, role

    def record(self, row):
        # Sample: Insert one enhancement row with its digests. Return its enhancement id.
        with transaction(self.role, self.database) as db:
            return db.execute(
                'INSERT INTO tunrai_prompt.enhancement(request_digest,session_ref,kind_key,template_digests,concept_keys,checklist_keys,history_refs,'
                'skill_digests,enhanced_digest,mode,model_calls,cost,sample_id,build_label,enhanced_text,shape,stages,model_family,score) '
                'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING enhancement_id',
                (row['requestDigest'], row['sessionRef'], row['kind'], row['templateDigests'], row['conceptKeys'], row['checklistKeys'],
                 Jsonb(row['historyRefs']), row['skillDigests'], row['enhancedDigest'], row['mode'], row['modelCalls'], row['cost'],
                 row.get('sampleId'), row.get('buildLabel'), row.get('enhancedText') or '', row.get('shape') or 'build',
                 row.get('stages') or [], row.get('modelFamily') or 'rules', Jsonb(row.get('score') or {}))).fetchone()['enhancement_id']

    def record_outcome(self, enhancement_id, reward, passed, failed):
        # Sample: Record enhancement E-1 with reward 1.5, passed 2 and failed 0. Read one outcome row. Insert the same id again. Keep one row.
        with transaction(self.role, self.database) as db:
            return db.execute(
                'INSERT INTO tunrai_prompt.enhancement_outcome(enhancement_id,reward,passed,failed) VALUES(%s,%s,%s,%s) '
                'ON CONFLICT DO NOTHING RETURNING enhancement_id',
                (enhancement_id, reward, passed, failed)).fetchone()


class Enhancer:
    def __init__(self, knowledge, recorder=None, manifests=DEFAULT_MANIFESTS, term_sets=None, history_source=None,
                 model=None, kinds=None, architecture_view=None):
        # Sample: Bind the published views of tunrai_test, a recorder, both manifests and no model. Hold no state between requests.
        self.knowledge, self.recorder, self.history_source, self.model, self.kinds = knowledge, recorder, history_source, model, kinds
        self.term_sets = load_manifest_terms(manifests) if term_sets is None else term_sets
        self.architecture_view = architecture_view

    @classmethod
    def for_database(cls, database, **options):
        # Sample: Build an enhancer for tunrai_test that reads views as tunrai_runtime and records as tunrai_evaluator.
        return cls(DbKnowledge(database), DbRecorder(database), **options)

    @classmethod
    def offline(cls, directory=SEED_DIRECTORY, **options):
        # Sample: Build an enhancer from the seed files. It records nothing.
        return cls(SeedKnowledge(directory), None, **options)

    def classify(self, request, kinds=None):
        # Sample: Request "Let a trader book a trade. If it is sent twice, count it once." Return kind idempotent-command with a score above 0.3. Limit kinds to that kind and request "fix the double book in booking". Return that kind.
        ranked = self.knowledge.rank(request, kinds)
        for row in ranked:
            row['score'] = round(min(1.0, row['matched'] / min(row['total'], SCORE_WORDS)), 4) if row['total'] else 0.0
        minimum = MIN_MATCHED if kinds is None else 1
        if ranked and ranked[0]['matched'] >= minimum and ranked[0]['score'] >= MIN_COVERAGE:
            return {'kind': ranked[0]['kind'], 'score': ranked[0]['score'], 'ranked': ranked}
        return {'kind': UNCLASSIFIED, 'score': ranked[0]['score'] if ranked else 0.0, 'ranked': ranked}

    def history(self, session_ref, terms, max_tokens=HISTORY_TOKENS):
        # Sample: Session C-1 holds the turn "All amounts are in USD." Search the term usd. Return turn:3 with its digest and the excerpt.
        empty = {'items': [], 'text': ''}
        if not session_ref or self.history_source is None or not session_enabled():
            return empty
        conversation = session_ref['conversationId']
        found, seen = [], set()
        for term in list(terms)[:HISTORY_SEARCHES]:
            if 'session' in session_ref:
                rows = self.history_source.search(session_ref['session'], conversation, term, 3)
            else:
                rows = self.history_source.search(conversation, term, 3)
            for row in rows:
                if row['id'] not in seen:
                    seen.add(row['id'])
                    found.append(row)
        items, used = [], 0
        for row in found:
            cost = len(row['excerpt']) // 4 + 1
            if used + cost > max_tokens:
                break
            used += cost
            items.append({'id': row['id'], 'digest': digest_text(row['excerpt']), 'excerpt': row['excerpt']})
        return {'items': items, 'text': '\n'.join(item['excerpt'] for item in items)}

    def check_blind(self, text):
        # Sample: Check text that names booking.go against a manifest with booking.go. Raise BlindCheckError naming file booking.go.
        found = blind_findings(text, self.term_sets)
        if found:
            raise BlindCheckError('Enhanced text names baseline terms: ' + ', '.join(found))

    def gather(self, request, kind, history_text):
        # Sample: Gather 8 concepts, the unanswered checklist questions, 4 templates and 4 skills for idempotent-command.
        knowledge = self.knowledge
        concepts = {row['concept_key']: row for row in knowledge.concepts(kind, request)}
        chosen = [key for key, row in sorted(concepts.items(), key=lambda pair: (-pair[1]['hits'], pair[0])) if row['hits']][:MAX_CONCEPTS]
        for key in sorted(concepts):
            if len(chosen) >= MIN_CONCEPTS:
                break
            if key not in chosen:
                chosen.append(key)
        links = knowledge.links(list(concepts))
        for source, target, relation in links:
            if relation == 'REQUIRES' and source in chosen and target not in chosen and len(chosen) < MAX_CONCEPTS + 4:
                chosen.append(target)
        order = stage_order(set(chosen), links)
        known = lexemes(request + ' ' + history_text)
        open_items = [item for item in knowledge.checklist(kind)
                      if not (lexemes(' '.join(item.get('answer_terms') or [])) & known)]
        open_items.sort(key=lambda item: (-item['weight'], item['item_key']))
        questions = [item for item in open_items if item.get('item_kind', 'ASK') == 'ASK'][:MAX_QUESTIONS]
        offers = [item for item in open_items if item.get('item_kind') == 'OFFER'][:MAX_QUESTIONS]
        return {'concepts': [concepts[key] for key in order], 'links': links, 'questions': questions, 'offers': offers,
                'templates': knowledge.templates(kind), 'skills': knowledge.skills(kind)}

    def compose(self, request, kind, score, parts, history, shape, assumptions, instruction=''):
        # Sample: Shape interview returns the currency question and no Stage DESIGN line. Shape implement returns Stage IMPLEMENTATION and Stage TESTS only.
        lines = [request, '', '--- Tunrai enhanced request (kind: ' + kind + ', match ' + str(score) + ', shape: ' + shape + ') ---']
        if history['items']:
            lines += ['Known from earlier turns:'] + ['- ' + item['excerpt'] for item in history['items']]
        if instruction:
            lines += [instruction]
        show_questions = shape == 'interview' and parts['questions']
        if show_questions:
            lines += ['Details the request does not give. Ask the user, or state your assumption and mark it:']
            lines += [str(number) + '. ' + item['question_text'] for number, item in enumerate(parts['questions'], 1)]
        if assumptions:
            lines += ['Assumptions:'] + ['- Assumption: ' + item['question_text'] for item in assumptions]
        if parts['offers'] and shape != 'interview':
            lines += ['Next steps to offer. The request does not ask for them. Do not build them. List them for the user:']
            lines += ['- ' + item['question_text'] for item in parts['offers']]
        elif parts['offers'] and shape == 'interview':
            lines += ['Next steps to offer. The request does not ask for them. Do not build them. List them for the user:']
            lines += ['- ' + item['question_text'] for item in parts['offers']]
        if parts['concepts'] and shape not in ('interview', 'review', 'research', 'unclassified'):
            names = {row['concept_key']: row['name'] for row in parts['concepts']}
            lines += ['Concepts to apply (required ones first):']
            for row in parts['concepts']:
                notes = ['{} {}'.format(relation.lower().replace('_', ' '), names[target]) for source, target, relation in parts['links']
                         if source == row['concept_key'] and target in names]
                lines.append('- ' + row['name'] + ': ' + row['definition'] + (' (' + '; '.join(notes) + ')' if notes else ''))
        for stage in SHAPE_STAGES.get(shape, ()):
            if stage in parts['templates']:
                lines += ['', 'Stage ' + stage + ' answer format:', parts['templates'][stage]['body'].rstrip()]
            if stage in parts['skills']:
                lines += ['How to answer in stage ' + stage + ': ' + parts['skills'][stage]['prompt_text'].strip()]
        return '\n'.join(lines) + '\n'

    def add_wins(self, text, kind, shape):
        # Sample: One passing booking prompt contains "idempotency key". The next build prompt for that kind contains that excerpt under Worked examples from passing runs.
        if shape not in ('build', 'spec', 'implement'):
            return text
        lines, used = [], 0
        for excerpt in self.knowledge.wins(kind, shape):
            piece = excerpt.split('Concepts to apply', 1)[-1].strip().replace('\n', ' ')[:240]
            if not piece or piece in text or blind_findings(piece, self.term_sets):
                continue
            cost = len(piece) // 4 + 1
            if used + cost > HISTORY_TOKENS:
                break
            lines.append(piece)
            used += cost
            if len(lines) == 2:
                break
        if not lines:
            return text
        return text.rstrip() + '\n\nWorked examples from passing runs:\n' + '\n'.join('- ' + line for line in lines) + '\n'

    def rewrite(self, text, request, family='rules', max_calls=MODEL_CALLS, cost_cap=MODEL_COST_CAP):
        # Sample: Family reasoning sends a system text with no "think step by step". A reply that drops the request is refused. The second refusal keeps the rules text.
        from langchain_core.messages import HumanMessage, SystemMessage
        if family not in FAMILY_PROMPTS:
            raise ValueError('Unknown model family: ' + family)
        calls = input_tokens = output_tokens = 0
        feedback = ''
        system = FAMILY_PROMPTS[family]
        while calls < max_calls and input_tokens * INPUT_RATE + output_tokens * OUTPUT_RATE < cost_cap:
            reply = self.model.invoke([SystemMessage(content=system), HumanMessage(content=text + feedback)])
            calls += 1
            usage = getattr(reply, 'usage_metadata', None) or {}
            input_tokens += int(usage.get('input_tokens') or 0)
            output_tokens += int(usage.get('output_tokens') or 0)
            answer = str(getattr(reply, 'content', '') or '')
            if answer.startswith(request) and not blind_findings(answer[len(request):], self.term_sets):
                text = answer if answer.endswith('\n') else answer + '\n'
                break
            feedback = '\n\nThe last rewrite was refused. Start with the request exactly and name no baseline file.'
        return text, calls, round(input_tokens * INPUT_RATE + output_tokens * OUTPUT_RATE, 6)

    def compare_result(self, request, special, session_ref, record, sample_id, build_label, model_family='rules'):
        # Sample: A compare request returns the compare text, kind comparative-research, one template digest and no model call. With record off write no row.
        text = special['text']
        rules, references = architecture_guidance(self.architecture_view, request, text[len(request):] if text.startswith(request) else text)
        if rules:
            text = text.rstrip() + '\n\nArchitecture guidance\n' + '\n'.join('- ' + rule for rule in rules) + '\n'
        self.check_blind(text[len(request):] if text.startswith(request) else text)
        digest = special.get('templateDigest') or special.get('catalogDigest')
        shape = special['kind']
        scored = score_prompt(request, text, SHAPE_STAGES.get(shape, ()), [])
        row = {'requestDigest': digest_text(request), 'sessionRef': session_ref['conversationId'] if session_ref else None,
               'kind': special['kind'], 'templateDigests': [digest] if digest else [], 'conceptKeys': [], 'checklistKeys': [],
               'historyRefs': [], 'skillDigests': [], 'enhancedDigest': digest_text(text), 'mode': 'RULES', 'modelCalls': 0,
               'cost': 0.0, 'score': scored, 'sampleId': sample_id, 'buildLabel': build_label,
               'enhancedText': text, 'shape': shape, 'stages': list(SHAPE_STAGES.get(shape, ())), 'modelFamily': model_family}
        enhancement_id = None
        if record:
            if self.recorder is None:
                raise ValueError('No recorder is configured')
            enhancement_id = self.recorder.record(row)
        result = {'text': text, 'record': row, 'enhancementId': enhancement_id, 'questions': []}
        if references:
            result['architectureRefs'] = references
        return result

    def enhance(self, request, session_ref=None, kinds=None, use_model=False, record=False, sample_id=None, build_label=None,
                answers=None, model_family='rules'):
        # Sample: Enhance "Let a trader book a trade. If it is sent twice, count it once." with no answers. Return the currency question and no stage template. Pass answers True. Return four stage templates.
        if not isinstance(request, str) or not request.strip():
            raise ValueError('Request must be a non-empty text')
        if model_family not in FAMILY_PROMPTS:
            raise ValueError('Unknown model family: ' + model_family)
        if kinds is None and self.kinds is None:
            detectors = [compare_intent, grill_intent]
            if theme_only(request):
                detectors.append(theme_intent)
            for detector in detectors:
                special = detector.enhance(request)
                if special is not None:
                    return self.compare_result(request, special, session_ref, record, sample_id, build_label, model_family)
        verdict = self.classify(request, kinds or self.kinds)
        task = match_task(request)
        if task and (verdict['kind'] == UNCLASSIFIED or (task['kind'] in ('review', 'research') and verdict['score'] < 0.6)):
            verdict = dict(verdict, kind=task['kind'], task=task)
        kind = verdict['kind']
        history = {'items': [], 'text': ''}
        answer_text = answers if isinstance(answers, str) else ''
        domain = kind not in (UNCLASSIFIED,) + TASK_KINDS
        if not domain:
            skills = self.knowledge.skills(None)
            parts = {'questions': [], 'offers': [], 'concepts': [], 'links': [], 'templates': {}, 'skills': {}}
            general = skills.get('ANY')
            audited = [general] if general and kind == UNCLASSIFIED else []
        else:
            checklist = self.knowledge.checklist(kind)
            terms = sorted(lexemes(request))[:4] + [item['answer_terms'][0] for item in checklist if item.get('answer_terms')]
            history = self.history(session_ref, terms)
            parts = self.gather(request, kind, history['text'] + ' ' + answer_text)
            audited = [parts['skills'][stage] for stage in STAGES if stage in parts['skills']]
        for skill in audited:
            audit_skill(skill)
        assumptions = list(parts['questions']) if answers is True else []
        open_questions = [] if answers is True else list(parts['questions'])
        shape = choose_shape(request, kind, open_questions, None if answers is None else answers)
        instruction = ''
        if task and kind == task['kind']:
            instruction = task['instruction']
        if kind == UNCLASSIFIED:
            text = request + '\n\n--- Tunrai enhanced request (kind: unclassified) ---\n' + (general['prompt_text'].strip() + '\n' if general else '')
            shown_skills = audited
        else:
            shown = [skill for skill in audited if skill['stage'] in SHAPE_STAGES.get(shape, ())]
            text = self.compose(request, kind, verdict['score'], parts, history, shape, assumptions, instruction)
            shown_skills = shown
        calls, cost = 0, 0.0
        before = score_prompt(request, text, SHAPE_STAGES.get(shape, ()), shown_skills if shape != 'interview' else [])
        if use_model and self.model is not None:
            rewritten, calls, cost = self.rewrite(text, request, model_family)
            after = score_prompt(request, rewritten, SHAPE_STAGES.get(shape, ()), shown_skills if shape != 'interview' else [])
            if len(after['missing']) <= len(before['missing']):
                text, before = rewritten, after
        text = self.add_wins(text, kind, shape)
        theme = theme_intent.enhance(request) if kinds is None and self.kinds is None and not theme_only(request) else None
        if theme is not None:
            text = text.rstrip() + '\n\n' + theme['text'][len(request):].strip() + '\n'
        rules, references = architecture_guidance(self.architecture_view, request, text[len(request):] if text.startswith(request) else text)
        intake = intake_guidance(request)
        if intake:
            rules.append(intake['rule'])
            references.append({'policyId': intake['policyId'], 'digest': digest_text(intake['rule'])})
        if rules:
            text = text.rstrip() + '\n\nArchitecture guidance\n' + '\n'.join('- ' + rule for rule in rules) + '\n'
        added = text[len(request):] if text.startswith(request) else text
        for item in history['items']:
            added = added.replace(item['excerpt'], '')
        blind_source = added
        if shape == 'interview':
            blind_source += '\n' + '\n'.join(row['definition'] for row in parts['concepts'])
        self.check_blind(blind_source)
        stages = [stage for stage in SHAPE_STAGES.get(shape, ()) if stage in parts['templates']]
        row = {'requestDigest': digest_text(request), 'sessionRef': session_ref['conversationId'] if session_ref else None, 'kind': kind,
               'templateDigests': [parts['templates'][stage]['digest'] for stage in stages] + ([theme['catalogDigest']] if theme else []),
               'conceptKeys': [] if shape == 'interview' else [item['concept_key'] for item in parts['concepts']],
               'checklistKeys': [item['item_key'] for item in open_questions + assumptions + parts['offers']],
               'historyRefs': [{'id': item['id'], 'digest': item['digest']} for item in history['items']],
               'skillDigests': [item['digest'] for item in audited], 'enhancedDigest': digest_text(text),
               'mode': 'RULES_PLUS_MODEL' if calls else 'RULES', 'modelCalls': calls, 'cost': cost, 'score': before,
               'sampleId': sample_id, 'buildLabel': build_label, 'enhancedText': text, 'shape': shape,
               'stages': stages, 'modelFamily': model_family}
        enhancement_id = None
        if record:
            if self.recorder is None:
                raise ValueError('No recorder is configured')
            enhancement_id = self.recorder.record(row)
        result = {'text': text, 'record': row, 'enhancementId': enhancement_id, 'questions': open_questions}
        if references:
            result['architectureRefs'] = references
        return result
