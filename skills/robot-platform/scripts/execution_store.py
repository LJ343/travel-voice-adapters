"""Durable same-intent command journal; SQLite transactions serialize concurrent sends."""
import datetime
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from api_client import RobotError, segment
from task_service import HANDOFF_ACTIONS, preview_command_id

DELIVERY_SESSION_ENV = 'RFOS_ROBOT_DELIVERY_SESSION_KEY'

def command_namespace(client):
    instance = client.config.get('state_namespace', 'robot-platform')
    if not isinstance(instance, str) or not instance.strip() or len(instance) > 128:
        raise RobotError('CONFIG_INVALID', 'state_namespace 必须为不超过128字符的非空接入实例标识。')
    return hashlib.sha256((client.base_url + ':' + instance).encode()).hexdigest()

def delivery_session_scope(config, session_key):
    identity = config.get('application_code') or config.get('state_namespace')
    if isinstance(identity, str) and identity and isinstance(session_key, str) and 0 < len(session_key) <= 512:
        return hashlib.sha256((identity + '\0' + session_key).encode('utf-8')).hexdigest()
    return None

def session_delivery(folder, client, scope):
    path = Path(folder) / 'commands.sqlite3'
    if path.is_symlink():
        raise RobotError('STATE_INVALID', '命令记录文件不能是符号链接。')
    if not path.is_file() or client is None:
        return None
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    try:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='delivery_sessions'").fetchone():
            return None
        row = db.execute('SELECT robot_id, task_id FROM delivery_sessions WHERE namespace=? AND scope=?',
                         (command_namespace(client), scope)).fetchone()
        return {'robot_id': row[0], 'task_id': row[1]} if row else None
    finally:
        db.close()

def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(',', ':'))


def baggage_approach_superseded(folder, client, robot_id, approach_task_id):
    """Check the durable movement history for this robot and application."""
    path = Path(folder) / 'commands.sqlite3'
    if path.is_symlink():
        raise RobotError('STATE_INVALID', '命令记录文件不能是符号链接。')
    if not path.is_file() or client is None:
        return False
    db = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=10)
    try:
        row = db.execute(
            """SELECT state, json_extract(response, '$.platformTaskId')
               FROM commands
               WHERE namespace=? AND path='/api/v1/external/tasks'
                 AND state IN ('ACCEPTED','UNKNOWN')
                 AND json_extract(body, '$.robotId')=?
                 AND json_extract(body, '$.taskType') IN ('CALL','DELIVERY','TRAY_TRANSFER','RECHARGE')
               ORDER BY rowid DESC LIMIT 1""",
            (command_namespace(client), robot_id),
        ).fetchone()
    finally:
        db.close()
    return row is not None and row != ('ACCEPTED', approach_task_id)

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()

class ExecutionStore:
    def __init__(self, directory, namespace):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = directory / 'commands.sqlite3'
        if self.path.is_symlink():
            raise RobotError('STATE_INVALID', '命令记录文件不能是符号链接。')
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        if os.name == 'posix': os.chmod(self.path, 0o600)
        self.db = sqlite3.connect(str(self.path), timeout=65, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute('PRAGMA synchronous=FULL')
        self.db.execute('''CREATE TABLE IF NOT EXISTS commands (
            namespace TEXT NOT NULL, operation_id TEXT NOT NULL, path TEXT NOT NULL,
            body TEXT NOT NULL, command_id TEXT NOT NULL, state TEXT NOT NULL,
            response TEXT, error TEXT, updated_at TEXT NOT NULL,
            PRIMARY KEY(namespace,operation_id), UNIQUE(namespace,command_id))''')
        self.db.execute('''CREATE TABLE IF NOT EXISTS delivery_sessions (
            namespace TEXT NOT NULL, scope TEXT NOT NULL, robot_id TEXT NOT NULL, task_id TEXT NOT NULL,
            PRIMARY KEY(namespace,scope))''')
        self.namespace = namespace
        # Independent lock transaction survives commits to the durable journal.
        # It prevents another process sending between UNKNOWN and our POST/result.
        lock_path = directory / 'sending-lock.sqlite3'
        if lock_path.is_symlink(): raise RobotError('STATE_INVALID', '发送锁文件不能是符号链接。')
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600); os.close(fd)
        if os.name == 'posix': os.chmod(lock_path, 0o600)
        self.lock = sqlite3.connect(str(lock_path), timeout=450, isolation_level=None)
        self.lock.execute('CREATE TABLE IF NOT EXISTS sending_lock (id INTEGER PRIMARY KEY)')

    def close(self):
        try: self.db.close()
        finally: self.lock.close()

    def record(self, operation_id, path, body):
        encoded = canonical(body)
        row = self.db.execute('SELECT * FROM commands WHERE namespace=? AND operation_id=?',
                              (self.namespace, operation_id)).fetchone()
        if row:
            if row['path'] != path or row['body'] != encoded:
                raise RobotError('OPERATION_CONFLICT', '同一请求来源标识已绑定不同参数；新业务意图须使用新标识。',
                                 commandId=row['command_id'])
            return row
        command_id = preview_command_id(operation_id, path, body)
        self.db.execute('INSERT INTO commands VALUES (?,?,?,?,?,?,?,?,?)',
                        (self.namespace, operation_id, path, encoded, command_id, 'READY', None, None, now()))
        return self.record(operation_id, path, body)

    def send(self, operation_id, path, body, validate, submit, *, delivery_scope=None):
        self.lock.execute('BEGIN IMMEDIATE')
        try:
            return self._send_locked(operation_id, path, body, validate, submit, delivery_scope)
        finally:
            self.lock.execute('ROLLBACK')

    def _send_locked(self, operation_id, path, body, validate, submit, delivery_scope):
        # Commit the UUID and complete original request before any POST.
        self.db.execute('BEGIN IMMEDIATE')
        try:
            row = self.record(operation_id, path, body)
            self.db.execute('COMMIT')
        except BaseException:
            self.db.execute('ROLLBACK'); raise
        self.db.execute('BEGIN IMMEDIATE')
        network_started = False
        command_id = row['command_id']
        try:
            row = self.record(operation_id, path, body)
            command_id = row['command_id']
            if row['state'] == 'ACCEPTED':
                result = {'data': json.loads(row['response']), 'commandId': command_id,
                          'replayed': True, 'networkPostSent': False, 'warnings': []}
                self.db.execute('COMMIT'); return result
            if row['state'] == 'REJECTED':
                error = json.loads(row['error'])
                raise RobotError(error.pop('code'), error.pop('message'), **error)
            warnings = []
            # UNKNOWN means the original POST may already have taken effect. Replay
            # only its exact persisted body, without making a new task or rechecking
            # current allowedActions which may have changed after acceptance.
            recovering = row['state'] == 'UNKNOWN'
            if recovering and body.get('taskType') == 'DOOR_OPEN':
                # The first POST may never have arrived. A retry could still open the door.
                try:
                    warnings = validate()
                except RobotError as error:
                    raise RobotError('ACCEPTANCE_UNKNOWN', '原开舱受理情况仍待核对，本轮未重发。' + error.message,
                                     acceptance='UNKNOWN', submitted=None, commandId=command_id,
                                     operationId=operation_id) from error
            if not recovering:
                warnings = validate()
                self.db.execute("UPDATE commands SET state='UNKNOWN', updated_at=? WHERE namespace=? AND operation_id=?",
                                (now(), self.namespace, operation_id))
                self.db.execute('COMMIT')
                self.db.execute('BEGIN IMMEDIATE')
                row = self.record(operation_id, path, body)
                # Another worker may have submitted after the durable UNKNOWN mark.
                if row['state'] == 'ACCEPTED':
                    result = {'data': json.loads(row['response']), 'commandId': command_id,
                              'replayed': True, 'networkPostSent': False, 'warnings': []}
                    self.db.execute('COMMIT'); return result
                if row['state'] == 'REJECTED':
                    error = json.loads(row['error'])
                    raise RobotError(error.pop('code'), error.pop('message'), **error)
            payload = {'commandId': command_id, **json.loads(row['body'])}
            try:
                network_started = True
                response = submit(payload)
                control = path.endswith('/commands')
                if (not isinstance(response, dict) or response.get('commandId') != command_id
                        or not isinstance(response.get('platformTaskId'), str) or not response['platformTaskId'].strip()
                        or response.get('status') not in (('CREATED','ACCEPTED') if control else ('CREATED',))
                        or (control and (response.get('action') != payload['action']
                                         or path != '/api/v1/external/tasks/' + segment(response['platformTaskId']) + '/commands'))):
                    raise RobotError('INVALID_RESPONSE', '受理响应缺少匹配的任务ID、commandId或状态；结果待确认。')
                self.db.execute("UPDATE commands SET state='ACCEPTED',response=?,error=NULL,updated_at=? WHERE namespace=? AND operation_id=?",
                                (canonical(response), now(), self.namespace, operation_id))
                delivery = (not control and body.get('taskType') == 'DELIVERY'
                            and 'destinationPointId' in body.get('parameters', {}))
                handoff = control and body.get('action') in HANDOFF_ACTIONS
                if delivery_scope and (delivery or handoff):
                    self.db.execute('INSERT OR REPLACE INTO delivery_sessions VALUES (?,?,?,?)',
                                    (self.namespace, delivery_scope, body.get('robotId', ''),
                                     response['platformTaskId']))
                self.db.execute('COMMIT')
                return {'data': response, 'commandId': command_id, 'replayed': recovering,
                        'networkPostSent': True, 'warnings': warnings}
            except RobotError as error:
                known_rejection = not recovering and error.context.get('status') in (400,401,403,404,409,422)
                state = 'REJECTED' if known_rejection else 'UNKNOWN'
                error.context.update(commandId=command_id, operationId=operation_id,
                                     submitted=None if state == 'UNKNOWN' else False,
                                     acceptance='UNKNOWN' if state == 'UNKNOWN' else 'REJECTED')
                self.db.execute('UPDATE commands SET state=?,error=?,updated_at=? WHERE namespace=? AND operation_id=?',
                                (state, canonical(error.as_dict()), now(), self.namespace, operation_id))
                self.db.execute('COMMIT')
                raise
        except (sqlite3.Error, OSError, ValueError, TypeError) as error:
            try:
                if self.db.in_transaction: self.db.execute('ROLLBACK')
            except sqlite3.Error: pass
            if network_started:
                raise RobotError('ACCEPTANCE_UNKNOWN', '请求可能已受理，但本地结果保存失败；保留原标识和参数恢复，不能换新命令。',
                                 submitted=None, acceptance='UNKNOWN', commandId=command_id,
                                 operationId=operation_id, localErrorType=type(error).__name__) from error
            raise RobotError('STATE_ERROR', '本地命令记录处理失败，未发出本次POST。',
                             submitted=False, commandId=command_id, operationId=operation_id) from error
        except BaseException:
            if self.db.in_transaction: self.db.execute('ROLLBACK')
            raise
