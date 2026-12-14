"""Sample: Import tunrai.common. Get the module tunrai_core.common. Without tunrai_core, use the copy below."""
import sys
try:
    from tunrai_core import common as _moved
    sys.modules[__name__] = _moved
except ImportError:
    import hashlib
    import json
    import uuid
    from psycopg.types.json import Jsonb


    def canonical(value):
        return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()


    def digest(value):
        return hashlib.sha256(value if isinstance(value, bytes) else canonical(value)).hexdigest()


    def uid():
        return str(uuid.uuid4())


    def audit(db, action, payload):
        db.execute('INSERT INTO tunrai_governance.audit(application_id,action,payload) VALUES(tunrai_core.application_id(),%s,%s)',
                   (action, Jsonb(payload)))


    def event(db, run_id, kind, payload):
        # The locked run is the single event-sequence owner. Consumers replay at least once.
        row = db.execute('UPDATE tunrai_agents.run SET revision=revision+1 WHERE application_id=tunrai_core.application_id() AND id=%s RETURNING revision', (run_id,)).fetchone()
        if not row:
            raise ValueError('Run is unavailable')
        db.execute('INSERT INTO tunrai_coordination.event VALUES(tunrai_core.application_id(),%s,%s,%s,%s,%s)',
                   (run_id, row['revision'], uid(), kind, Jsonb(payload)))


    class Conflict(ValueError):
        pass
