from flask import Flask, render_template, request, redirect, url_for, session, flash
import pymysql
import requests
import random
from datetime import datetime, timedelta

app = Flask(__name__)
app.secret_key = 'movie_secret_key_for_session'

DB_CONFIG = {
    'host': 'movie-db-hyena121-36b4.l.aivencloud.com',
    'port': 25704,
    'user': 'avnadmin',
    'password': 'AVNS_o5yQdN5yjdQQaXlIkxo',
    'database': 'defaultdb',
    'charset': 'utf8mb4',
    'cursorclass': pymysql.cursors.DictCursor,
    'ssl': {'ssl': True}
}

TMDB_API_KEY = '24ca33c2a16eac9b835797ccbf30a954'

GENRE_MAP = {
    28: '액션', 12: '모험', 16: '애니메이션', 35: '코미디', 80: '범죄',
    99: '다큐멘터리', 18: '드라마', 10751: '가족', 14: '판타지', 36: '역사',
    27: '공포', 10402: '음악', 9648: '미스터리', 10749: '로맨스', 878: 'SF',
    10770: 'TV영화', 53: '스릴러', 10752: '전쟁', 37: '서부'
}

BASE_PRICE = 15000
DISABLED_PRICE = 5000
MORNING_DISCOUNT = 3000   # 조조 (06:00 ~ 10:00)
LATE_DISCOUNT = 1500      # 심야 (22:00 ~ 23:59, 00:00)


def get_db():
    return pymysql.connect(**DB_CONFIG)


def get_time_type_and_price(start_time_str):
    """start_time_str: 'HH:MM' or 'HH:MM:SS'"""
    parts = start_time_str.split(':')
    hour = int(parts[0])
    minute = int(parts[1])
    total_min = hour * 60 + minute

    # 조조영화: 06:00 ~ 10:00 (360 ~ 600)
    if 360 <= total_min <= 600:
        return '조조', BASE_PRICE - MORNING_DISCOUNT
    # 심야영화: 22:00 ~ 24:00 (1320 ~ 1439 또는 0)
    elif total_min >= 1320 or total_min == 0:
        return '심야', BASE_PRICE - LATE_DISCOUNT
    else:
        return '일반', BASE_PRICE


def calc_end_time(start_time_str, runtime):
    parts = start_time_str.split(':')
    hour = int(parts[0])
    minute = int(parts[1])
    total_min = hour * 60 + minute + (runtime or 110)
    end_h = total_min // 60
    end_m = total_min % 60
    return f"{end_h:02d}:{end_m:02d}"


def ensure_schedules_for_theater(cursor, movie_id, theater_id):
    """특정 영화와 특정 극장(DB시네마_A~E)에 대해 랜덤 상영시간(06:00~23:50)과 랜덤 상영관 시간표가 없으면 자동 생성"""
    cursor.execute(
        """
        SELECT COUNT(*) AS cnt
        FROM schedule sc
        JOIN screen scr ON sc.screen_id = scr.screen_id
        WHERE sc.movie_id = %s AND scr.theater_id = %s
        """,
        (movie_id, theater_id)
    )
    if cursor.fetchone()['cnt'] > 0:
        return

    cursor.execute("SELECT screen_id, screen_name FROM screen WHERE theater_id = %s ORDER BY screen_id", (theater_id,))
    screens = cursor.fetchall()
    if not screens:
        return

    s_date = (datetime.now() + timedelta(days=1)).strftime('%Y-%m-%d')

    # 영화별·극장별로 3~5개의 랜덤 상영 회차 생성 (오전 6시 ~ 자정 12시 사이)
    num_shows = random.randint(3, 5)
    # 06:00 ~ 23:45 사이 15분 단위 랜덤 시각 후보 생성 후 중복 없이 선택
    all_minutes = list(range(6 * 60, 23 * 60 + 50, 15))
    chosen_minutes = sorted(random.sample(all_minutes, num_shows))

    for total_m in chosen_minutes:
        h = total_m // 60
        m = total_m % 60
        start_time = f"{h:02d}:{m:02d}:00"
        chosen_screen = random.choice(screens)
        try:
            cursor.execute(
                """
                INSERT IGNORE INTO schedule (movie_id, screen_id, screen_date, start_time)
                VALUES (%s, %s, %s, %s)
                """,
                (movie_id, chosen_screen['screen_id'], s_date, start_time)
            )
        except pymysql.err.OperationalError:
            return


# 1. 메인 페이지 (영화 목록 + 포스터 출력)
@app.route('/')
def index():
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            sql = """
                SELECT m.*
                FROM movie m
                ORDER BY m.release_date DESC, m.movie_id DESC
            """
            cursor.execute(sql)
            movies = cursor.fetchall()
        return render_template('index.html', movies=movies)
    finally:
        conn.close()


# 2. 현재 상영작 조회 (TMDB API 동기화 + 줄거리/평점/감독/포스터 수집)
@app.route('/sync_tmdb', methods=['POST'])
def sync_tmdb():
    conn = get_db()
    added_count = 0
    try:
        base_url = "https://api.themoviedb.org/3/movie/now_playing"
        params_p1 = {
            'api_key': TMDB_API_KEY,
            'language': 'ko-KR',
            'region': 'KR',
            'page': 1
        }
        first_res = requests.get(base_url, params=params_p1).json()

        if 'results' not in first_res:
            flash("TMDB API 호출에 실패했습니다.")
            return redirect(url_for('index'))

        total_pages = min(first_res.get('total_pages', 1), 2)
        all_movies = first_res['results']

        for page in range(2, total_pages + 1):
            params_next = {
                'api_key': TMDB_API_KEY,
                'language': 'ko-KR',
                'region': 'KR',
                'page': page
            }
            res = requests.get(base_url, params=params_next).json()
            all_movies.extend(res.get('results', []))

        with conn.cursor() as cursor:
            cursor.execute("SELECT theater_id FROM theater ORDER BY theater_id")
            theater_ids = [row['theater_id'] for row in cursor.fetchall()]

            for m in all_movies:
                title = m.get('title', '').strip()
                if not title:
                    continue

                tmdb_id = m.get('id')
                poster_path = m.get('poster_path')
                if not poster_path:
                    fb_res = requests.get(
                        f"https://api.themoviedb.org/3/movie/{tmdb_id}",
                        params={'api_key': TMDB_API_KEY}
                    ).json()
                    poster_path = fb_res.get('poster_path')

                if not poster_path:
                    continue

                poster_url = "https://image.tmdb.org/t/p/w500" + poster_path
                overview = m.get('overview') or ''
                vote_average = round(float(m.get('vote_average') or 0.0), 1)

                det_res = requests.get(
                    f"https://api.themoviedb.org/3/movie/{tmdb_id}",
                    params={
                        'api_key': TMDB_API_KEY,
                        'language': 'ko-KR',
                        'append_to_response': 'credits'
                    }
                ).json()

                runtime = det_res.get('runtime') or 110
                if runtime <= 0:
                    runtime = 110
                if not overview:
                    overview = det_res.get('overview') or '등록된 줄거리 정보가 없습니다.'

                director = ''
                credits = det_res.get('credits', {})
                for crew in credits.get('crew', []):
                    if crew.get('job') == 'Director':
                        director = crew.get('name', '')
                        break

                cursor.execute("SELECT movie_id FROM movie WHERE title = %s", (title,))
                existing = cursor.fetchone()
                if existing:
                    cursor.execute(
                        """
                        UPDATE movie
                        SET poster_url = %s, tmdb_id = %s, overview = %s,
                            vote_average = %s, director = %s, runtime = %s
                        WHERE movie_id = %s
                        """,
                        (poster_url, tmdb_id, overview, vote_average, director, runtime, existing['movie_id'])
                    )
                    for t_id in theater_ids:
                        ensure_schedules_for_theater(cursor, existing['movie_id'], t_id)
                    continue

                genre_ids = m.get('genre_ids', [])
                genre = GENRE_MAP.get(genre_ids[0], '드라마') if genre_ids else '일반'
                release_date = m.get('release_date') or '2026-12-01'
                age_rating = '청불' if m.get('adult') else '12세'

                cursor.execute(
                    """
                    INSERT INTO movie (title, genre, runtime, age_rating, release_date, poster_url, tmdb_id, overview, vote_average, director)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (title, genre, runtime, age_rating, release_date, poster_url, tmdb_id, overview, vote_average, director)
                )
                new_movie_id = cursor.lastrowid
                added_count += 1
                for t_id in theater_ids:
                    ensure_schedules_for_theater(cursor, new_movie_id, t_id)

        conn.commit()
        flash(f'현재 상영작 조회 완료! 신규 영화 {added_count}편이 업데이트되었습니다.')
    except Exception as e:
        conn.rollback()
        flash(f'조회 중 오류 발생: {str(e)}')
    finally:
        conn.close()

    return redirect(url_for('index'))


# 3. 회원가입
@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        member_id = request.form['member_id']
        password = request.form['password']
        name = request.form['name']
        phone = request.form['phone']
        birth = request.form['birth']

        conn = get_db()
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT * FROM member WHERE member_id = %s OR phone = %s", (member_id, phone))
                if cursor.fetchone():
                    flash('이미 사용 중인 아이디 또는 전화번호입니다.')
                    return redirect(url_for('register'))

                cursor.execute(
                    """
                    INSERT INTO member (member_id, password, name, phone, birth, grade)
                    VALUES (%s, %s, %s, %s, %s, '일반')
                    """,
                    (member_id, password, name, phone, birth)
                )
            conn.commit()
            flash('회원가입이 완료되었습니다! 로그인해 주세요.')
            return redirect(url_for('login'))
        finally:
            conn.close()
    return render_template('register.html')


# 4. 로그인
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        member_id = request.form['member_id']
        password = request.form['password']

        conn = get_db()
        try:
            with conn.cursor() as cursor:
                cursor.execute("SELECT * FROM member WHERE member_id = %s AND password = %s", (member_id, password))
                user = cursor.fetchone()
                if user:
                    session['member_id'] = user['member_id']
                    session['name'] = user['name']
                    flash(f"{user['name']}님 환영합니다!")
                    return redirect(url_for('index'))
                else:
                    flash('아이디 또는 비밀번호가 일치하지 않습니다.')
        finally:
            conn.close()
    return render_template('login.html')


# 5. 로그아웃
@app.route('/logout')
def logout():
    session.clear()
    flash('로그아웃 되었습니다.')
    return redirect(url_for('index'))


# 6. 영화 상세 소개 / 극장 선택 시 시간표 전환 (토글 방식)
@app.route('/movie/<int:movie_id>')
def movie_detail(movie_id):
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute("SELECT * FROM movie WHERE movie_id = %s", (movie_id,))
            movie = cursor.fetchone()
            if not movie:
                flash('영화를 찾을 수 없습니다.')
                return redirect(url_for('index'))

            cursor.execute("SELECT * FROM theater ORDER BY theater_id")
            theaters = cursor.fetchall()

            # 기본값: None (어떤 극장도 선택되지 않은 상태 -> 영화 소개창 표시)
            selected_theater_id = request.args.get('theater_id', type=int)
            selected_theater = None
            schedules = []

            if selected_theater_id:
                selected_theater = next((t for t in theaters if t['theater_id'] == selected_theater_id), None)
                if selected_theater:
                    ensure_schedules_for_theater(cursor, movie_id, selected_theater_id)
                    conn.commit()

                    sc_sql = """
                        SELECT 
                            sc.schedule_id,
                            scr.screen_name,
                            DATE_FORMAT(sc.screen_date, '%%Y-%%m-%%d') AS screen_date,
                            TIME_FORMAT(sc.start_time, '%%H:%%i') AS start_time
                        FROM schedule sc
                        JOIN screen scr ON sc.screen_id = scr.screen_id
                        WHERE sc.movie_id = %s AND scr.theater_id = %s
                        ORDER BY sc.start_time, scr.screen_name
                    """
                    cursor.execute(sc_sql, (movie_id, selected_theater_id))
                    schedules = cursor.fetchall()

                    for sc in schedules:
                        sc['end_time'] = calc_end_time(sc['start_time'], movie['runtime'])
                        t_type, t_price = get_time_type_and_price(sc['start_time'])
                        sc['time_type'] = t_type
                        sc['normal_price'] = t_price

            rt = movie.get('runtime') or 0
            movie['runtime_fmt'] = f"{rt // 60}h {rt % 60}m" if rt >= 60 else f"{rt}m"
            movie['vote_percent'] = int(round((movie.get('vote_average') or 0.0) * 10))

        return render_template(
            'movie_detail.html',
            movie=movie,
            theaters=theaters,
            selected_theater=selected_theater,
            schedules=schedules
        )
    finally:
        conn.close()


# 7. 좌석 선택 페이지 (조조/심야/장애인석 차등 가격 반영)
@app.route('/reserve/<int:schedule_id>')
def reserve_page(schedule_id):
    if 'member_id' not in session:
        flash('영화 예매는 회원 전용 기능입니다. 로그인 또는 회원가입을 진행해 주세요.')
        return redirect(url_for('login'))

    conn = get_db()
    try:
        with conn.cursor() as cursor:
            sc_sql = """
                SELECT 
                    sc.schedule_id, mv.title AS movie_title, mv.age_rating, mv.poster_url,
                    th.theater_name, scr.screen_name,
                    DATE_FORMAT(sc.screen_date, '%%Y-%%m-%%d') AS screen_date,
                    TIME_FORMAT(sc.start_time, '%%H:%%i') AS start_time
                FROM schedule sc
                JOIN movie mv ON sc.movie_id = mv.movie_id
                JOIN screen scr ON sc.screen_id = scr.screen_id
                JOIN theater th ON scr.theater_id = th.theater_id
                WHERE sc.schedule_id = %s
            """
            cursor.execute(sc_sql, (schedule_id,))
            schedule = cursor.fetchone()
            if not schedule:
                flash('상영 일정을 찾을 수 없습니다.')
                return redirect(url_for('index'))

            t_type, normal_price = get_time_type_and_price(schedule['start_time'])
            schedule['time_type'] = t_type
            schedule['normal_price'] = normal_price
            schedule['disabled_price'] = DISABLED_PRICE

            seat_sql = """
                SELECT 
                    s.seat_id,
                    s.row_num,
                    s.col_num,
                    CONCAT(s.row_num, LPAD(s.col_num, 2, '0')) AS seat_name,
                    s.seat_grade,
                    CASE WHEN rs.seat_id IS NOT NULL THEN 1 ELSE 0 END AS is_reserved
                FROM seat s
                JOIN schedule sc ON s.screen_id = sc.screen_id
                LEFT JOIN reservation r ON sc.schedule_id = r.schedule_id AND r.res_status = '예매완료'
                LEFT JOIN res_seat rs ON r.res_id = rs.res_id AND s.seat_id = rs.seat_id
                WHERE sc.schedule_id = %s
                ORDER BY s.row_num, s.col_num
            """
            cursor.execute(seat_sql, (schedule_id,))
            seats = cursor.fetchall()

            seat_map = {}
            for s in seats:
                seat_map.setdefault(s['row_num'], {})[s['col_num']] = s

        return render_template('reserve.html', schedule=schedule, seat_map=seat_map)
    finally:
        conn.close()


# 8. 결제 페이지
@app.route('/payment', methods=['POST'])
def payment_page():
    if 'member_id' not in session:
        return redirect(url_for('login'))

    schedule_id = request.form.get('schedule_id')
    seat_ids_str = request.form.get('seat_ids', '')
    if not seat_ids_str:
        flash('선택된 좌석이 없습니다.')
        return redirect(url_for('reserve_page', schedule_id=schedule_id))

    seat_ids = [int(x) for x in seat_ids_str.split(',') if x]

    conn = get_db()
    try:
        with conn.cursor() as cursor:
            sc_sql = """
                SELECT sc.schedule_id, mv.title AS movie_title, th.theater_name, scr.screen_name,
                       DATE_FORMAT(sc.screen_date, '%%Y-%%m-%%d') AS screen_date,
                       TIME_FORMAT(sc.start_time, '%%H:%%i') AS start_time
                FROM schedule sc
                JOIN movie mv ON sc.movie_id = mv.movie_id
                JOIN screen scr ON sc.screen_id = scr.screen_id
                JOIN theater th ON scr.theater_id = th.theater_id
                WHERE sc.schedule_id = %s
            """
            cursor.execute(sc_sql, (schedule_id,))
            schedule = cursor.fetchone()
            t_type, normal_price = get_time_type_and_price(schedule['start_time'])

            fmt = ','.join(['%s'] * len(seat_ids))
            cursor.execute(
                f"""
                SELECT CONCAT(row_num, LPAD(col_num, 2, '0')) AS seat_name, seat_grade
                FROM seat WHERE seat_id IN ({fmt})
                ORDER BY row_num, col_num
                """,
                seat_ids
            )
            seat_rows = cursor.fetchall()
            total_amount = 0
            seat_names = []
            for r in seat_rows:
                seat_names.append(r['seat_name'])
                total_amount += DISABLED_PRICE if r['seat_grade'] == '장애인석' else normal_price

        return render_template(
            'payment.html',
            schedule=schedule,
            time_type=t_type,
            seat_ids=seat_ids_str,
            seat_names=', '.join(seat_names),
            total_amount=total_amount
        )
    finally:
        conn.close()


# 9. 결제 처리
@app.route('/process_payment', methods=['POST'])
def process_payment():
    if 'member_id' not in session:
        return redirect(url_for('login'))

    member_id = session['member_id']
    schedule_id = int(request.form['schedule_id'])
    seat_ids = [int(x) for x in request.form['seat_ids'].split(',') if x]
    pay_method = request.form['pay_method']

    conn = get_db()
    try:
        conn.begin()
        with conn.cursor() as cursor:
            fmt = ','.join(['%s'] * len(seat_ids))
            cursor.execute(
                f"""
                SELECT COUNT(*) AS cnt FROM reservation r
                JOIN res_seat rs ON r.res_id = rs.res_id
                WHERE r.schedule_id = %s AND r.res_status = '예매완료' AND rs.seat_id IN ({fmt})
                """,
                [schedule_id] + seat_ids
            )
            if cursor.fetchone()['cnt'] > 0:
                conn.rollback()
                flash('이미 다른 회원이 예매한 좌석이 포함되어 있습니다. 다시 선택해 주세요.')
                return redirect(url_for('reserve_page', schedule_id=schedule_id))

            cursor.execute(
                "SELECT TIME_FORMAT(start_time, '%%H:%%i') AS start_time FROM schedule WHERE schedule_id = %s",
                (schedule_id,)
            )
            start_time = cursor.fetchone()['start_time']
            _, normal_price = get_time_type_and_price(start_time)

            cursor.execute(f"SELECT seat_grade FROM seat WHERE seat_id IN ({fmt})", seat_ids)
            amount = sum(DISABLED_PRICE if row['seat_grade'] == '장애인석' else normal_price for row in cursor.fetchall())

            cursor.execute(
                "INSERT INTO reservation (member_id, schedule_id, res_status) VALUES (%s, %s, '예매완료')",
                (member_id, schedule_id)
            )
            res_id = cursor.lastrowid

            for sid in seat_ids:
                cursor.execute("INSERT INTO res_seat (res_id, seat_id) VALUES (%s, %s)", (res_id, sid))

            cursor.execute(
                "INSERT INTO payment (res_id, amount, pay_method, pay_status) VALUES (%s, %s, %s, '결제완료')",
                (res_id, amount, pay_method)
            )

        conn.commit()
        return redirect(url_for('complete_page', res_id=res_id))
    except Exception as e:
        conn.rollback()
        flash(f'결제 처리 중 오류가 발생했습니다: {str(e)}')
        return redirect(url_for('index'))
    finally:
        conn.close()


# 10. 결제완료 페이지
@app.route('/complete/<int:res_id>')
def complete_page(res_id):
    if 'member_id' not in session:
        return redirect(url_for('login'))

    conn = get_db()
    try:
        with conn.cursor() as cursor:
            comp_sql = """
                SELECT 
                    r.res_id, mv.title AS movie_title, th.theater_name, scr.screen_name,
                    DATE_FORMAT(sc.screen_date, '%%Y-%%m-%%d') AS screen_date,
                    TIME_FORMAT(sc.start_time, '%%H:%%i') AS start_time,
                    GROUP_CONCAT(CONCAT(st.row_num, LPAD(st.col_num, 2, '0')) ORDER BY st.row_num, st.col_num SEPARATOR ', ') AS seats,
                    p.amount, p.pay_method, r.res_status
                FROM reservation r
                JOIN schedule sc ON r.schedule_id = sc.schedule_id
                JOIN movie mv ON sc.movie_id = mv.movie_id
                JOIN screen scr ON sc.screen_id = scr.screen_id
                JOIN theater th ON scr.theater_id = th.theater_id
                JOIN res_seat rs ON r.res_id = rs.res_id
                JOIN seat st ON rs.seat_id = st.seat_id
                JOIN payment p ON r.res_id = p.res_id
                WHERE r.res_id = %s AND r.member_id = %s
                GROUP BY r.res_id, mv.title, th.theater_name, scr.screen_name, sc.screen_date, sc.start_time, p.amount, p.pay_method, r.res_status
            """
            cursor.execute(comp_sql, (res_id, session['member_id']))
            reservation = cursor.fetchone()
        return render_template('complete.html', reservation=reservation)
    finally:
        conn.close()


# 11. 마이페이지
@app.route('/mypage')
def mypage():
    if 'member_id' not in session:
        flash('로그인이 필요한 페이지입니다.')
        return redirect(url_for('login'))

    member_id = session['member_id']
    conn = get_db()
    try:
        with conn.cursor() as cursor:
            cursor.execute(
                """
                SELECT member_id, name, phone, birth, grade, DATE_FORMAT(created_at, '%%Y-%%m-%%d') AS created_at
                FROM member WHERE member_id = %s
                """,
                (member_id,)
            )
            member = cursor.fetchone()

            my_res_sql = """
                SELECT 
                    r.res_id, mv.title AS movie_title, th.theater_name, scr.screen_name,
                    DATE_FORMAT(sc.screen_date, '%%Y-%%m-%%d') AS screen_date,
                    TIME_FORMAT(sc.start_time, '%%H:%%i') AS start_time,
                    GROUP_CONCAT(CONCAT(st.row_num, LPAD(st.col_num, 2, '0')) ORDER BY st.row_num, st.col_num SEPARATOR ', ') AS seats,
                    p.amount, p.pay_method, r.res_status
                FROM reservation r
                JOIN schedule sc ON r.schedule_id = sc.schedule_id
                JOIN movie mv ON sc.movie_id = mv.movie_id
                JOIN screen scr ON sc.screen_id = scr.screen_id
                JOIN theater th ON scr.theater_id = th.theater_id
                JOIN res_seat rs ON r.res_id = rs.res_id
                JOIN seat st ON rs.seat_id = st.seat_id
                JOIN payment p ON r.res_id = p.res_id
                WHERE r.member_id = %s
                GROUP BY r.res_id, mv.title, th.theater_name, scr.screen_name, sc.screen_date, sc.start_time, p.amount, p.pay_method, r.res_status
                ORDER BY r.res_id DESC
            """
            cursor.execute(my_res_sql, (member_id,))
            reservations = cursor.fetchall()
        return render_template('mypage.html', member=member, reservations=reservations)
    finally:
        conn.close()


# 12. 예매 취소
@app.route('/cancel/<int:res_id>', methods=['POST'])
def cancel_reservation(res_id):
    if 'member_id' not in session:
        return redirect(url_for('login'))

    conn = get_db()
    try:
        conn.begin()
        with conn.cursor() as cursor:
            cursor.execute("UPDATE reservation SET res_status = '취소' WHERE res_id = %s AND member_id = %s", (res_id, session['member_id']))
            cursor.execute("UPDATE payment SET pay_status = '환불완료' WHERE res_id = %s", (res_id,))
        conn.commit()
        flash('예매가 취소되었습니다. 해당 좌석은 다시 예매 가능 상태로 전환되었습니다.')
    finally:
        conn.close()
    return redirect(url_for('mypage'))


if __name__ == '__main__':
    app.run(debug=True)
```[cite: 17]
