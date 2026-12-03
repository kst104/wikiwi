"""응급실 퇴원환자 챗봇 (프로토타입)

응급실 진료를 보고 귀가한 환자가, 퇴원 시 받은 **1인 1토큰 링크**로 들어와
자기 방문의 EMR 차트 원문에 근거한 간단한 질문("약 언제 먹어요?", "실밥은
언제 풀어요?", "어떤 증상이면 다시 와야 해요?")에 즉답을 받는 기능.

설계 요점
─────────
1. 1인 1토큰    : 토큰 1개 = 방문 1건. 링크에 그 방문의 차트 원문만 묶인다.
2. red-flag     : (a) 시스템 프롬프트로 "진단·처방 금지, 악화·애매하면 재내원/119"
                  (b) 파이썬 키워드 트립와이어 — 모델과 무관하게 응급 증상이면
                      무조건 119/재내원 배너를 최상단에 띄운다.
3. 비식별       : 차트 저장 시 주민번호·전화·이메일 등 식별자 best-effort 제거.
4. 동의·만료    : 환자 건강정보 이용 동의 게이트 + 토큰 만료 + 수동 폐기(revoke).

LLM 경로
────────
이 저장소 관례(app.py: "별도 지정 없는 한 모든 LLM 호출은 DeepSeek")를 따라
주입받은 `llm_complete`(DeepSeek)를 사용한다. Claude로 바꾸려면 `_llm()` 한
함수만 교체하면 된다(하단 주석 참고).

주의(프로토타입 한계) — PR 설명 참조:
 - 토큰 링크는 bearer 방식이라 링크를 가진 사람은 열람 가능 → 짧은 만료 + 폐기로 완화.
 - 차트 원문이 외부 LLM API로 전송됨 → 동의·비식별 전제, 실환경은 BAA/온프레 검토 필요.
 - 저장 암호화·요청 제한(rate limit)은 미구현.
"""

import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta

from flask import request, jsonify, render_template


# ── red-flag: 즉시 재내원/119를 띄울 응급 증상 키워드 ──────────────────────────
# 환자 질문 텍스트에서 하나라도 걸리면 모델 답과 무관하게 최상단 경고를 붙인다.
RED_FLAG_PATTERNS = [
    r'가슴.{0,8}(통증|아프|아파|아퍼|답답|쥐|조여|뻐근)', r'흉통',
    r'숨.{0,4}(안|못|차|가쁘|막|힘들|쉬기)', r'호흡\s*곤란', r'숨막',
    r'의식', r'쓰러', r'기절', r'실신', r'경련', r'발작',
    r'마비', r'한\s*쪽.{0,4}(힘|감각|저림|안)', r'어눌', r'발음.{0,4}(안|어)', r'얼굴.{0,6}(처짐|비뚤|돌아)',
    r'피.{0,3}(토|뱉)', r'토혈', r'각혈', r'혈변', r'흑색변', r'대변.{0,4}검',
    r'대량\s*출혈', r'멈추지\s*않\w*\s*출혈', r'계속\s*피',
    r'39\s*도', r'40\s*도', r'고열', r'열.{0,4}안\s*떨어',
    r'임신.{0,6}(출혈|배|하혈)', r'하혈',
    r'자살', r'죽고\s*싶', r'해치',
    r'삼\w*\s*(못|안|어려|힘들)', r'아나필', r'붓\w*\s*(목|혀|입술)', r'두드러기\w*\s*숨',
    r'심\w*\s*(두통|어지)', r'심하게\s*어지', r'식은땀', r'목\w*\s*뻣',
]
_RED_FLAG_RE = re.compile('|'.join(RED_FLAG_PATTERNS))

RED_FLAG_BANNER = (
    '⚠️ 지금 말씀하신 증상은 응급일 수 있습니다. 챗봇 답을 기다리지 마시고 '
    '즉시 119에 전화하거나 가까운 응급실로 다시 오세요.'
)

DISCLAIMER = (
    '이 안내는 참고용이며 진단·처방을 대신하지 않습니다. 증상이 나빠지거나 '
    '판단이 어려우면 담당 의료진 또는 응급실(119)에 문의하세요.'
)


def _redact(text: str) -> str:
    """차트 저장 전 식별자 best-effort 제거. 임상 수치(용량·검사치)는 건드리지 않는다."""
    if not text:
        return ''
    text = re.sub(r'\b\d{6}\s*[-~]\s*\d{7}\b', '[주민번호]', text)          # 주민등록번호
    text = re.sub(r'\b01[016-9][-\s]?\d{3,4}[-\s]?\d{4}\b', '[연락처]', text)  # 휴대폰
    text = re.sub(r'\b0\d{1,2}[-\s]?\d{3,4}[-\s]?\d{4}\b', '[연락처]', text)   # 유선
    text = re.sub(r'[\w.+-]+@[\w-]+\.[\w.-]+', '[이메일]', text)             # 이메일
    return text


def _red_flag(question: str) -> bool:
    return bool(_RED_FLAG_RE.search(question or ''))


def register_er_chat(app, llm_complete, data_dir):
    """app.py 에서 호출: 응급실 챗봇 라우트를 Flask 앱에 등록한다.

    llm_complete(prompt, max_tokens=...) : app.py의 DeepSeek 호출 함수 주입
    data_dir                             : Path, DATA_DIR
    """
    ER_DB_PATH = data_dir / 'er_chat.db'         # PHI 격리를 위해 별도 DB 파일
    STAFF_KEY = (os.environ.get('ER_STAFF_KEY', '') or '').strip()
    DEFAULT_TTL_HOURS = 72                        # 토큰 기본 만료: 3일

    # ── LLM 경로 (교체 지점) ──────────────────────────────────────────────
    #  현재: 저장소 관례대로 DeepSeek(llm_complete).
    #  Claude로 바꾸려면 이 함수만 교체:
    #      from anthropic import Anthropic
    #      _client = Anthropic()  # ANTHROPIC_API_KEY 환경변수
    #      def _llm(prompt):
    #          m = _client.messages.create(model="claude-opus-5-5",
    #                  max_tokens=700, messages=[{"role":"user","content":prompt}])
    #          return "".join(b.text for b in m.content if b.type == "text")
    def _llm(prompt: str) -> str:
        return llm_complete(prompt, max_tokens=700)

    def _db():
        conn = sqlite3.connect(str(ER_DB_PATH))
        conn.row_factory = sqlite3.Row
        return conn

    def _init(conn):
        conn.execute("""
            CREATE TABLE IF NOT EXISTS er_visits (
                token       TEXT PRIMARY KEY,
                label       TEXT,
                chart_text  TEXT,
                created_at  TEXT,
                expires_at  TEXT,
                consent_at  TEXT,
                revoked     INTEGER DEFAULT 0
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS er_chat_log (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                token      TEXT,
                role       TEXT,
                content    TEXT,
                red_flag   INTEGER DEFAULT 0,
                created_at TEXT
            )
        """)
        conn.commit()

    def _get_visit(conn, token):
        row = conn.execute('SELECT * FROM er_visits WHERE token=?', (token,)).fetchone()
        if not row:
            return None, 'not_found'
        if row['revoked']:
            return None, 'revoked'
        try:
            if row['expires_at'] and datetime.fromisoformat(row['expires_at']) < datetime.now():
                return None, 'expired'
        except Exception:
            pass
        return row, None

    def _staff_ok():
        """스태프 전용 엔드포인트 보호: ER_STAFF_KEY 가 설정돼 있으면 헤더 일치 요구,
        미설정(로컬 개발)인 경우 로컬호스트에서만 허용."""
        if STAFF_KEY:
            return request.headers.get('X-ER-Key', '') == STAFF_KEY
        return request.remote_addr in ('127.0.0.1', '::1', 'localhost')

    # ── 스태프: 퇴원 시 토큰(=환자 링크) 발급 ────────────────────────────
    @app.route('/er/new', methods=['POST'])
    def er_new():
        if not _staff_ok():
            return jsonify({'error': 'unauthorized (ER_STAFF_KEY 필요)'}), 401
        body = request.get_json(silent=True) or {}
        chart_text = (body.get('chart_text') or '').strip()
        if not chart_text:
            return jsonify({'error': 'chart_text required (EMR 차트 원문)'}), 400
        label = (body.get('label') or '').strip()[:120]   # 식별정보 넣지 말 것(방문일/주상병 정도)
        try:
            ttl = int(body.get('ttl_hours') or DEFAULT_TTL_HOURS)
        except (TypeError, ValueError):
            ttl = DEFAULT_TTL_HOURS
        ttl = max(1, min(ttl, 24 * 14))                   # 1시간 ~ 14일

        token = secrets.token_urlsafe(24)
        now = datetime.now()
        conn = _db(); _init(conn)
        conn.execute(
            'INSERT INTO er_visits(token,label,chart_text,created_at,expires_at,consent_at,revoked) '
            'VALUES(?,?,?,?,?,?,0)',
            (token, label, _redact(chart_text), now.isoformat(),
             (now + timedelta(hours=ttl)).isoformat(), None)
        )
        conn.commit(); conn.close()

        url = url_for_chat(token)
        return jsonify({'token': token, 'url': url,
                        'expires_at': (now + timedelta(hours=ttl)).isoformat()})

    def url_for_chat(token):
        # request.host_url 로 절대 URL(문자/카톡/ QR 로 보낼 링크) 구성
        base = request.host_url.rstrip('/')
        return f'{base}/er/chat/{token}'

    # ── 스태프: 토큰 폐기 ─────────────────────────────────────────────────
    @app.route('/er/revoke/<token>', methods=['POST'])
    def er_revoke(token):
        if not _staff_ok():
            return jsonify({'error': 'unauthorized'}), 401
        conn = _db(); _init(conn)
        conn.execute('UPDATE er_visits SET revoked=1 WHERE token=?', (token,))
        conn.commit(); conn.close()
        return jsonify({'ok': True})

    # ── 환자: 챗봇 페이지 ────────────────────────────────────────────────
    @app.route('/er/chat/<token>')
    def er_chat_page(token):
        conn = _db(); _init(conn)
        visit, err = _get_visit(conn, token)
        consented = bool(visit and visit['consent_at'])
        conn.close()
        if err:
            msg = {'not_found': '유효하지 않은 링크입니다.',
                   'expired': '링크 사용 기간이 지났습니다. 병원에 문의하세요.',
                   'revoked': '사용이 종료된 링크입니다.'}.get(err, '열 수 없는 링크입니다.')
            return render_template('er_chat.html', token=token, invalid=msg,
                                   consented=False, disclaimer=DISCLAIMER), 410
        return render_template('er_chat.html', token=token, invalid=None,
                               consented=consented, disclaimer=DISCLAIMER)

    # ── 환자: 동의 기록 ───────────────────────────────────────────────────
    @app.route('/er/chat/<token>/consent', methods=['POST'])
    def er_consent(token):
        conn = _db(); _init(conn)
        visit, err = _get_visit(conn, token)
        if err:
            conn.close()
            return jsonify({'error': err}), 410
        conn.execute('UPDATE er_visits SET consent_at=? WHERE token=?',
                     (datetime.now().isoformat(), token))
        conn.commit(); conn.close()
        return jsonify({'ok': True})

    # ── 환자: 질문 → 답변 ─────────────────────────────────────────────────
    @app.route('/er/chat/<token>/ask', methods=['POST'])
    def er_ask(token):
        conn = _db(); _init(conn)
        visit, err = _get_visit(conn, token)
        if err:
            conn.close()
            return jsonify({'error': err}), 410
        if not visit['consent_at']:
            conn.close()
            return jsonify({'error': 'consent_required'}), 403

        question = ((request.get_json(silent=True) or {}).get('question') or '').strip()
        if not question:
            conn.close()
            return jsonify({'error': 'question required'}), 400
        question = question[:1000]

        red = _red_flag(question)

        # 최근 대화 맥락(간단히 최근 6턴)
        hist = conn.execute(
            'SELECT role, content FROM er_chat_log WHERE token=? ORDER BY id DESC LIMIT 6',
            (token,)
        ).fetchall()
        hist = list(reversed(hist))
        hist_text = '\n'.join(f"{'환자' if h['role']=='user' else '도우미'}: {h['content']}" for h in hist)

        prompt = _build_prompt(visit['chart_text'], hist_text, question, red)
        try:
            answer = _llm(prompt).strip()
        except Exception as e:
            conn.close()
            return jsonify({'error': f'답변 생성 오류: {e}'}), 502

        if red:
            answer = f'{RED_FLAG_BANNER}\n\n{answer}'

        now = datetime.now().isoformat()
        conn.execute('INSERT INTO er_chat_log(token,role,content,red_flag,created_at) VALUES(?,?,?,?,?)',
                     (token, 'user', question, 1 if red else 0, now))
        conn.execute('INSERT INTO er_chat_log(token,role,content,red_flag,created_at) VALUES(?,?,?,?,?)',
                     (token, 'assistant', answer, 1 if red else 0, now))
        conn.commit(); conn.close()

        return jsonify({'answer': answer, 'red_flag': red, 'disclaimer': DISCLAIMER})

    return app


def _build_prompt(chart_text: str, hist_text: str, question: str, red: bool) -> str:
    """응급실 퇴원 도우미 프롬프트 — 차트 범위 내에서만, 진단·처방 금지, 쉬운 한국어."""
    red_note = ''
    if red:
        red_note = ('\n[중요] 환자 질문에 응급 가능성이 있는 증상이 포함됨. 답변 첫 문장에서 '
                    '반드시 즉시 119/응급실 재내원을 권고할 것.\n')
    return f"""당신은 '응급실 퇴원 안내 도우미'입니다. 방금 응급실 진료를 보고 귀가한 환자가,
자신의 진료 내용에 대해 묻는 질문에 답합니다.

반드시 지킬 규칙:
1. 아래 [진료 기록] 안에 있는 내용에 근거해서만 답한다. 기록에 없는 내용은 추측하지 말고
   "그 부분은 진료 기록에 없어 담당 의료진에게 확인하셔야 합니다"라고 말한다.
2. 새로운 진단을 내리거나, 약을 바꾸거나, 용량을 조정하는 등의 처방은 절대 하지 않는다.
3. 증상이 나빠지거나, 판단이 애매하거나, 조금이라도 걱정되면 "응급실 재내원 또는 119"를
   권고한다. 안전을 최우선으로, 과소평가하지 말 것.
4. 쉬운 한국어로 짧고 분명하게(불릿 2~5개 이내). 전문용어는 쉬운 말로 풀어서.
5. 개인 식별정보(이름·연락처 등)는 답변에 쓰지 않는다.
{red_note}
[진료 기록 (EMR 차트 원문, 비식별)]
{chart_text}

[이전 대화]
{hist_text if hist_text else '(없음)'}

[환자 질문]
{question}

위 규칙을 지켜 한국어로 답하세요. 마지막에 한 줄로 "증상이 심해지면 응급실로 다시 오세요" 취지의
안내를 덧붙이세요."""
