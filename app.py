import os
import sqlite3
from datetime import datetime
from flask import (Flask, render_template, request, redirect, url_for,
                   flash, session, send_file)
from werkzeug.security import generate_password_hash, check_password_hash
import pandas as pd
import time

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(APP_DIR, 'attendance.db')

app = Flask(__name__)
app.secret_key = "change_this_to_a_random_secret_in_production"

# ----------------------------
# Database helpers
# ----------------------------
def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db_connection()
    c = conn.cursor()
    # users table
    c.execute('''
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT UNIQUE NOT NULL,
        password TEXT NOT NULL,
        role TEXT NOT NULL
    )
    ''')
    # attendance table
    c.execute('''
    CREATE TABLE IF NOT EXISTS attendance (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        clock_in TEXT,
        clock_out TEXT,
        date TEXT NOT NULL,
        FOREIGN KEY (user_id) REFERENCES users(id)
    )
    ''')
    conn.commit()
    conn.close()
    seed_users_if_needed()

def seed_users_if_needed():
    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) AS cnt FROM users")
    cnt = c.fetchone()['cnt']
    if cnt == 0:
        # create an admin and two staff users
        users = [
            ('admin', generate_password_hash('admin123'), 'admin'),
            ('john', generate_password_hash('12345'), 'staff'),
            ('mary', generate_password_hash('12345'), 'staff')
        ]
        c.executemany("INSERT INTO users (username, password, role) VALUES (?, ?, ?)", users)
        conn.commit()
    conn.close()

# initialize DB on startup
init_db()

# ----------------------------
# Auth helpers
# ----------------------------
def login_user(user_row):
    session['user_id'] = user_row['id']
    session['username'] = user_row['username']
    session['role'] = user_row['role']

def logout_user():
    session.clear()

def current_user():
    if 'user_id' in session:
        return {'id': session['user_id'], 'username': session['username'], 'role': session['role']}
    return None

# ----------------------------
# Routes
# ----------------------------
@app.route('/', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()

        if not username or not password:
            flash("Enter both username and password", "error")
            return redirect(url_for('login'))

        conn = get_db_connection()
        c = conn.cursor()
        c.execute("SELECT * FROM users WHERE username = ?", (username,))
        row = c.fetchone()
        conn.close()

        if row and check_password_hash(row['password'], password):
            login_user(row)
            flash(f"Welcome, {row['username']}!", "success")
            if row['role'] == 'admin':
                return redirect(url_for('admin_dashboard'))
            else:
                return redirect(url_for('staff_home'))
        else:
            flash("Invalid credentials", "error")
            return redirect(url_for('login'))

    # GET
    if current_user():
        if current_user()['role'] == 'admin':
            return redirect(url_for('admin_dashboard'))
        else:
            return redirect(url_for('staff_home'))
    return render_template('login.html')

@app.route('/logout')
def logout():
    logout_user()
    flash("Logged out", "success")
    return redirect(url_for('login'))

# Staff home: show buttons and personal history
@app.route('/home', methods=['GET'])
def staff_home():
    user = current_user()
    if not user or user['role'] != 'staff':
        flash("Please login as staff to access that page", "error")
        return redirect(url_for('login'))

    conn = get_db_connection()
    c = conn.cursor()
    c.execute("SELECT * FROM attendance WHERE user_id = ? ORDER BY date DESC, id DESC", (user['id'],))
    rows = c.fetchall()
    conn.close()
    return render_template('staff_home.html', user=user, records=rows)

# Clock in
@app.route('/clock_in', methods=['POST'])
def clock_in():
    user = current_user()
    if not user or user['role'] != 'staff':
        flash("Please login as staff", "error")
        return redirect(url_for('login'))

    today = datetime.now().strftime('%Y-%m-%d')
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    conn = get_db_connection()
    c = conn.cursor()
    # Check if there's already a record for today with clock_in (prevent double clock in)
    c.execute("SELECT * FROM attendance WHERE user_id = ? AND date = ?", (user['id'], today))
    row = c.fetchone()
    if row:
        flash("You already have a record for today. If you forgot to clock out earlier, use Clock Out.", "error")
    else:
        c.execute("INSERT INTO attendance (user_id, clock_in, clock_out, date) VALUES (?, ?, ?, ?)",
                  (user['id'], timestamp, None, today))
        conn.commit()
        flash("Clock In recorded", "success")
    conn.close()
    return redirect(url_for('staff_home'))

# Clock out
@app.route('/clock_out', methods=['POST'])
def clock_out():
    user = current_user()
    if not user or user['role'] != 'staff':
        flash("Please login as staff", "error")
        return redirect(url_for('login'))

    today = datetime.now().strftime('%Y-%m-%d')
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    conn = get_db_connection()
    c = conn.cursor()
    # find today's record without clock_out
    c.execute("SELECT * FROM attendance WHERE user_id = ? AND date = ? AND (clock_out IS NULL OR clock_out = '') ORDER BY id DESC LIMIT 1",
              (user['id'], today))
    row = c.fetchone()
    if row:
        c.execute("UPDATE attendance SET clock_out = ? WHERE id = ?", (timestamp, row['id']))
        conn.commit()
        flash("Clock Out recorded", "success")
    else:
        flash("No open clock-in found for today. Are you sure you clocked in?", "error")
    conn.close()
    return redirect(url_for('staff_home'))

# Admin dashboard with filter + export
@app.route('/admin', methods=['GET', 'POST'])
def admin_dashboard():
    user = current_user()
    if not user or user['role'] != 'admin':
        flash("Please login as admin", "error")
        return redirect(url_for('login'))

    filter_type = request.args.get('filter', 'all')  # default all
    conn = get_db_connection()
    c = conn.cursor()

    # Build query based on filter
    if filter_type == 'daily':
        query = "SELECT a.*, u.username FROM attendance a JOIN users u ON a.user_id = u.id WHERE a.date = date('now') ORDER BY a.date DESC, a.id DESC"
        params = ()
    elif filter_type == 'weekly':
        # last 7 days (including today)
        query = "SELECT a.*, u.username FROM attendance a JOIN users u ON a.user_id = u.id WHERE a.date >= date('now','-6 days') ORDER BY a.date DESC, a.id DESC"
        params = ()
    elif filter_type == 'monthly':
        # same year-month as now
        query = "SELECT a.*, u.username FROM attendance a JOIN users u ON a.user_id = u.id WHERE strftime('%Y-%m', a.date) = strftime('%Y-%m', 'now') ORDER BY a.date DESC, a.id DESC"
        params = ()
    elif filter_type == 'yearly':
        query = "SELECT a.*, u.username FROM attendance a JOIN users u ON a.user_id = u.id WHERE strftime('%Y', a.date) = strftime('%Y', 'now') ORDER BY a.date DESC, a.id DESC"
        params = ()
    else:
        query = "SELECT a.*, u.username FROM attendance a JOIN users u ON a.user_id = u.id ORDER BY a.date DESC, a.id DESC"
        params = ()

    c.execute(query, params)
    rows = c.fetchall()
    conn.close()
    return render_template('admin_dashboard.html', records=rows, filter_type=filter_type)

# Export endpoint (download Excel)
@app.route('/export')
def export():
    user = current_user()
    if not user or user['role'] != 'admin':
        flash("Please login as admin", "error")
        return redirect(url_for('login'))

    filter_type = request.args.get('filter', 'all')

    conn = get_db_connection()
    c = conn.cursor()

    if filter_type == 'daily':
        query = "SELECT a.id, u.username, a.clock_in, a.clock_out, a.date FROM attendance a JOIN users u ON a.user_id = u.id WHERE a.date = date('now') ORDER BY a.date DESC, a.id DESC"
    elif filter_type == 'weekly':
        query = "SELECT a.id, u.username, a.clock_in, a.clock_out, a.date FROM attendance a JOIN users u ON a.user_id = u.id WHERE a.date >= date('now','-6 days') ORDER BY a.date DESC, a.id DESC"
    elif filter_type == 'monthly':
        query = "SELECT a.id, u.username, a.clock_in, a.clock_out, a.date FROM attendance a JOIN users u ON a.user_id = u.id WHERE strftime('%Y-%m', a.date) = strftime('%Y-%m', 'now') ORDER BY a.date DESC, a.id DESC"
    elif filter_type == 'yearly':
        query = "SELECT a.id, u.username, a.clock_in, a.clock_out, a.date FROM attendance a JOIN users u ON a.user_id = u.id WHERE strftime('%Y', a.date) = strftime('%Y', 'now') ORDER BY a.date DESC, a.id DESC"
    else:
        query = "SELECT a.id, u.username, a.clock_in, a.clock_out, a.date FROM attendance a JOIN users u ON a.user_id = u.id ORDER BY a.date DESC, a.id DESC"

    df = pd.read_sql_query(query, conn)
    conn.close()

    if df.empty:
        flash("No records to export for the selected filter.", "error")
        return redirect(url_for('admin_dashboard', filter=filter_type))

    # Create a file name with timestamp
    ts = int(time.time())
    filename = f"attendance_export_{filter_type}_{ts}.xlsx"
    filepath = os.path.join(APP_DIR, filename)
    df.to_excel(filepath, index=False)

    # send file
    return send_file(filepath, as_attachment=True)

# Small utility to create a new staff user (for admin; simple)
@app.route('/create_user', methods=['POST'])
def create_user():
    user = current_user()
    if not user or user['role'] != 'admin':
        flash("Admin only", "error")
        return redirect(url_for('login'))

    username = request.form.get('new_username', '').strip()
    password = request.form.get('new_password', '').strip()
    role = request.form.get('new_role', 'staff')

    if not username or not password:
        flash("Provide username and password", "error")
        return redirect(url_for('admin_dashboard'))

    conn = get_db_connection()
    c = conn.cursor()
    try:
        c.execute("INSERT INTO users (username, password, role) VALUES (?, ?, ?)",
                  (username, generate_password_hash(password), role))
        conn.commit()
        flash("User created", "success")
    except sqlite3.IntegrityError:
        flash("Username already exists", "error")
    finally:
        conn.close()

    return redirect(url_for('admin_dashboard'))

if __name__ == '__main__':
    app.run(debug=True)
