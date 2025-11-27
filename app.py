import os
import re
import json
import tempfile
import base64
from datetime import datetime
from flask import Flask, request, render_template, redirect, url_for, send_file, flash, session, jsonify
from werkzeug.utils import secure_filename
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from flask_sqlalchemy import SQLAlchemy
import google.generativeai as genai
from difflib import SequenceMatcher
from reportlab.lib.pagesizes import letter, A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch
from reportlab.lib import colors
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_JUSTIFY
import html
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.chart import BarChart, PieChart, LineChart, Reference
from io import BytesIO

# API Configuration
GENAI_API_KEY = "AIzaSyDWeIKjSmsKrPcGref_GL6YNgr1LYwlb5s"
genai.configure(api_key=GENAI_API_KEY)

ALLOWED_IMAGE_EXT = {"png", "jpg", "jpeg"}
ALLOWED_JSON_EXT = {"json"}

app = Flask(__name__)
app.secret_key = "change_this_secret_key_2024"
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10MB
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///evaluation_system.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db = SQLAlchemy(app)
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'
login_manager.login_message = 'Please login to access this page.'


# Database Models
class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(100), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)  # 'hod', 'teacher', or 'student'
    name = db.Column(db.String(100), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    # Relationships
    evaluations = db.relationship('Evaluation', backref='student', lazy=True, foreign_keys='Evaluation.student_id')
    queries = db.relationship('Query', backref='student', lazy=True, foreign_keys='Query.student_id')
    notifications = db.relationship('Notification', backref='user', lazy=True, foreign_keys='Notification.user_id')
    messages = db.relationship('Message', backref='sender', lazy=True, foreign_keys='Message.sender_id')


class Evaluation(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    extracted_text = db.Column(db.Text, nullable=True)
    results = db.Column(db.Text, nullable=False)  # JSON string
    overall = db.Column(db.Text, nullable=False)  # JSON string
    analysis = db.Column(db.Text, nullable=False)  # JSON string
    report_path = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    teacher = db.relationship('User', foreign_keys=[teacher_id])


class Query(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    evaluation_id = db.Column(db.Integer, db.ForeignKey('evaluation.id'), nullable=True)
    question = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(20), default='pending')  # 'pending', 'accepted', 'rejected'
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    evaluation = db.relationship('Evaluation', backref='queries')


class Message(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    query_id = db.Column(db.Integer, db.ForeignKey('query.id'), nullable=False)
    sender_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    receiver_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    content = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    
    query_rel = db.relationship('Query', backref='messages')
    receiver = db.relationship('User', foreign_keys=[receiver_id])


class Notification(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    type = db.Column(db.String(50), nullable=False)  # 'query', 'message', 'evaluation'
    title = db.Column(db.String(200), nullable=False)
    message = db.Column(db.Text, nullable=False)
    link = db.Column(db.String(500), nullable=True)
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


# Jinja2 filter for JSON parsing
@app.template_filter('from_json')
def from_json_filter(value):
    if isinstance(value, str):
        return json.loads(value)
    return value


def allowed_file(filename, allow_set):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in allow_set


def call_ocr_using_gemini(image_bytes):
    """Send image to Gemini and extract text."""
    model = genai.GenerativeModel("gemini-2.5-flash")
    prompt = """Please carefully read all the handwritten text in this image. 
    Extract the text exactly as written, maintaining the question numbers and answers.
    Format: Q1: [answer], Q2: [answer], etc.
    Be precise and include all visible text."""
    
    image_base64 = base64.b64encode(image_bytes).decode("utf-8")
    response = model.generate_content([
        prompt,
        {"mime_type": "image/jpeg", "data": image_base64}
    ])
    extracted = getattr(response, "text", None)
    if not extracted:
        extracted = str(response)
    return extracted


def parse_answers_from_text(text):
    """Parse numbered answers from OCR text."""
    answers = {}
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    pattern = re.compile(r"^\s*(?:Q\s*)?(?P<num>\d{1,3})\s*[\.\):-]\s*(?P<ans>.+)$", re.MULTILINE)
    matches = list(pattern.finditer(text))
    if matches:
        for m in matches:
            answers[int(m.group("num"))] = m.group("ans").strip()
        return answers
    # fallback: simple line split
    lines = [ln.strip() for ln in text.split("\n") if ln.strip()]
    for i, ln in enumerate(lines, start=1):
        answers[i] = ln
    return answers


def text_based_evaluate_answer(student_answer, expected_answer, marks):
    """
    Direct text comparison evaluation using Gemini AI.
    Compares the extracted text with expected answer without re-processing images.
    """
    try:
        model = genai.GenerativeModel("gemini-2.5-flash")
        prompt = f"""You are an expert evaluator. Compare these two text answers carefully.

EXPECTED ANSWER: {expected_answer}

STUDENT'S EXTRACTED ANSWER: {student_answer}

TOTAL MARKS FOR THIS QUESTION: {marks}

Evaluate based on:
1. Semantic similarity - Do they convey the same meaning?
2. Correctness of key concepts mentioned
3. Completeness - Are all important points covered?
4. Accuracy of information

IMPORTANT: You are comparing TEXT to TEXT. The student answer is already extracted text from handwriting.

Respond ONLY with valid JSON in this exact format (no markdown, no code blocks):
{{
    "score": <number between 0 and {marks}>,
    "feedback": "<brief 1-2 sentence feedback>",
    "confidence": <number between 0.0 and 1.0>,
    "key_points_covered": ["point1", "point2"],
    "missing_points": ["missing1", "missing2"]
}}"""
        
        response = model.generate_content(prompt)
        result_text = response.text.strip()
        
        # Remove markdown code blocks if present
        result_text = re.sub(r'^```json\s*', '', result_text)
        result_text = re.sub(r'^```\s*', '', result_text)
        result_text = re.sub(r'\s*```$', '', result_text)
        result_text = result_text.strip()
        
        # Extract JSON from response
        json_match = re.search(r'\{.*\}', result_text, re.DOTALL)
        if json_match:
            result = json.loads(json_match.group())
            
            # Validate and sanitize the response
            score = float(result.get("score", 0))
            score = max(0, min(score, marks))  # Clamp between 0 and marks
            
            return {
                "score": round(score, 2),
                "feedback": result.get("feedback", "Evaluated successfully"),
                "confidence": float(result.get("confidence", 0.5)),
                "key_points_covered": result.get("key_points_covered", []),
                "missing_points": result.get("missing_points", [])
            }
        else:
            raise ValueError("No valid JSON found in response")
            
    except Exception as e:
        print(f"Semantic evaluation error: {e}")
        # Fallback to basic string similarity
        sim = SequenceMatcher(None, student_answer.lower().strip(), expected_answer.lower().strip()).ratio()
        score = round(marks * sim, 2)
        return {
            "score": score,
            "feedback": f"Fallback evaluation (similarity: {sim:.2%}). Review manually for accuracy.",
            "confidence": sim,
            "key_points_covered": [],
            "missing_points": ["Manual review needed"]
        }


def evaluate_student_answers(student_answers, answer_key):
    """Evaluate student answers against answer key with text-based semantic analysis."""
    key_dict = {}
    if isinstance(answer_key, dict):
        for k, v in answer_key.items():
            key_dict[int(k)] = v if isinstance(v, dict) else {"answer": str(v), "marks": 1, "type": "text"}
    elif isinstance(answer_key, list):
        for item in answer_key:
            key_dict[int(item["q"])] = item

    results = {}
    total_marks = 0
    gained = 0
    strengths = []
    weaknesses = []

    for q, details in key_dict.items():
        expected = str(details.get("answer", "")).strip()
        marks = float(details.get("marks", 1))
        total_marks += marks
        student_ans = student_answers.get(q, "").strip()
        
        if student_ans:
            # Use text-based evaluation (no image processing)
            print(f"Evaluating Q{q}: '{student_ans}' vs '{expected}'")
            eval_result = text_based_evaluate_answer(student_ans, expected, marks)
            score = eval_result.get("score", 0)
            feedback = eval_result.get("feedback", "")
            confidence = eval_result.get("confidence", 0)
            key_points = eval_result.get("key_points_covered", [])
            missing_points = eval_result.get("missing_points", [])
        else:
            score = 0
            feedback = "No answer provided"
            confidence = 0
            key_points = []
            missing_points = [expected]

        gained += score
        results[q] = {
            "expected": expected,
            "student": student_ans,
            "marks": marks,
            "score": round(score, 2),
            "feedback": feedback,
            "confidence": round(confidence, 2),
            "key_points_covered": key_points,
            "missing_points": missing_points
        }

        # Determine strengths and weaknesses
        percentage = (score / marks * 100) if marks > 0 else 0
        if percentage >= 75:
            strengths.append(q)
        else:
            weaknesses.append(q)

    analysis = {
        "strengths": strengths,
        "weaknesses": weaknesses,
        "suggested_improvements": [
            f"Q{q}: Focus on - {', '.join(results[q]['missing_points'][:3])}" if results[q]['missing_points'] 
            else f"Q{q}: Review and improve understanding"
            for q in weaknesses[:10]  # Limit to top 10
        ]
    }

    overall = {
        "total_marks": round(total_marks, 2),
        "gained_marks": round(gained, 2),
        "percentage": round((gained / total_marks * 100) if total_marks > 0 else 0, 2)
    }

    return results, overall, analysis


def escape_html_for_pdf(text):
    """Escape HTML characters for safe PDF rendering."""
    if not text:
        return ""
    # Escape HTML entities
    text = html.escape(str(text))
    # Replace newlines with <br/> for PDF
    text = text.replace('\n', '<br/>')
    return text


def generate_pdf_report(report_data, output_path):
    """Generate a PDF report from the evaluation data."""
    doc = SimpleDocTemplate(output_path, pagesize=A4,
                           rightMargin=72, leftMargin=72,
                           topMargin=72, bottomMargin=18)
    
    # Container for the 'Flowable' objects
    elements = []
    
    # Define styles
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'CustomTitle',
        parent=styles['Heading1'],
        fontSize=24,
        textColor=colors.HexColor('#667eea'),
        spaceAfter=30,
        alignment=TA_CENTER,
        fontName='Helvetica-Bold'
    )
    
    heading_style = ParagraphStyle(
        'CustomHeading',
        parent=styles['Heading2'],
        fontSize=16,
        textColor=colors.HexColor('#764ba2'),
        spaceAfter=12,
        spaceBefore=20,
        fontName='Helvetica-Bold'
    )
    
    subheading_style = ParagraphStyle(
        'CustomSubHeading',
        parent=styles['Heading3'],
        fontSize=14,
        textColor=colors.HexColor('#333333'),
        spaceAfter=10,
        spaceBefore=12,
        fontName='Helvetica-Bold'
    )
    
    normal_style = styles['Normal']
    normal_style.fontSize = 11
    normal_style.leading = 14
    
    # Title
    elements.append(Paragraph("📊 Handwritten Answer Evaluation Report", title_style))
    elements.append(Paragraph(f"Generated on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", 
                             ParagraphStyle('Date', parent=normal_style, alignment=TA_CENTER, fontSize=10)))
    elements.append(Spacer(1, 0.3*inch))
    
    # Overall Performance Summary
    elements.append(Paragraph("Overall Performance Summary", heading_style))
    
    overall = report_data['overall']
    summary_data = [
        ['Total Marks', f"{overall['total_marks']}"],
        ['Marks Obtained', f"{overall['gained_marks']}"],
        ['Percentage', f"{overall['percentage']}%"]
    ]
    
    summary_table = Table(summary_data, colWidths=[3*inch, 3*inch])
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#667eea')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 12),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, 1), (-1, -1), colors.HexColor('#f5f5f5')),
        ('GRID', (0, 0), (-1, -1), 1, colors.grey),
        ('FONTSIZE', (0, 1), (-1, -1), 11),
    ]))
    elements.append(summary_table)
    elements.append(Spacer(1, 0.3*inch))
    
    # Performance Analysis
    elements.append(Paragraph("Performance Analysis", heading_style))
    analysis = report_data['analysis']
    
    if analysis['strengths']:
        strengths_text = ', '.join([f"Q{q}" for q in analysis['strengths']])
        elements.append(Paragraph(f"<b>✅ Strengths:</b> {strengths_text}", normal_style))
    
    if analysis['weaknesses']:
        weaknesses_text = ', '.join([f"Q{q}" for q in analysis['weaknesses']])
        elements.append(Paragraph(f"<b>⚠️ Areas for Improvement:</b> {weaknesses_text}", normal_style))
    
    elements.append(Spacer(1, 0.2*inch))
    
    # Suggested Improvements
    if analysis.get('suggested_improvements'):
        elements.append(Paragraph("💡 Suggested Improvements", subheading_style))
        for improvement in analysis['suggested_improvements']:
            improvement_text = escape_html_for_pdf(improvement)
            elements.append(Paragraph(f"• {improvement_text}", normal_style))
        elements.append(Spacer(1, 0.2*inch))
    
    elements.append(PageBreak())
    
    # Extracted Text
    elements.append(Paragraph("Extracted Text from Image", heading_style))
    extracted_text = report_data.get('extracted_text', 'N/A')
    # Wrap long text and escape HTML
    wrapped_text = extracted_text[:500] + "..." if len(extracted_text) > 500 else extracted_text
    wrapped_text = escape_html_for_pdf(wrapped_text)
    elements.append(Paragraph(f"<font face='Courier' size='9'>{wrapped_text}</font>", normal_style))
    elements.append(Spacer(1, 0.3*inch))
    
    # Detailed Question Analysis
    elements.append(Paragraph("Detailed Question Analysis", heading_style))
    results = report_data['results']
    
    # Sort question numbers as integers (keys are strings in JSON)
    for q_num in sorted(results.keys(), key=lambda x: int(x) if x.isdigit() else 0):
        r = results[q_num]
        percentage = (r['score'] / r['marks'] * 100) if r['marks'] > 0 else 0
        
        # Question header
        elements.append(Paragraph(f"Question {q_num} - Score: {r['score']}/{r['marks']} ({percentage:.1f}%)", 
                                 subheading_style))
        
        # Answer comparison table
        expected_text = escape_html_for_pdf(r['expected'][:200] + ('...' if len(r['expected']) > 200 else ''))
        student_text = escape_html_for_pdf((r['student'] if r['student'] else 'No answer provided')[:200] + 
             ('...' if len(r.get('student', '')) > 200 else ''))
        
        q_data = [
            ['Expected Answer:', expected_text],
            ['Student Answer:', student_text],
        ]
        
        q_table = Table(q_data, colWidths=[2*inch, 4.5*inch])
        q_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (0, -1), colors.HexColor('#e8e8e8')),
            ('ALIGN', (0, 0), (0, -1), 'LEFT'),
            ('ALIGN', (1, 0), (1, -1), 'LEFT'),
            ('FONTNAME', (0, 0), (0, -1), 'Helvetica-Bold'),
            ('FONTSIZE', (0, 0), (-1, -1), 10),
            ('GRID', (0, 0), (-1, -1), 1, colors.grey),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('LEFTPADDING', (0, 0), (-1, -1), 6),
            ('RIGHTPADDING', (0, 0), (-1, -1), 6),
            ('TOPPADDING', (0, 0), (-1, -1), 8),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
        ]))
        elements.append(q_table)
        elements.append(Spacer(1, 0.15*inch))
        
        # Feedback
        feedback_text = escape_html_for_pdf(r['feedback'])
        elements.append(Paragraph(f"<b>AI Feedback:</b> {feedback_text}", normal_style))
        elements.append(Paragraph(f"<b>Confidence:</b> {r['confidence']*100:.1f}%", normal_style))
        
        # Key points
        if r.get('key_points_covered'):
            points_text = ', '.join([escape_html_for_pdf(p) for p in r['key_points_covered'][:5]])  # Limit to 5 points
            elements.append(Paragraph(f"<b>✅ Key Points Covered:</b> {points_text}", normal_style))
        
        # Missing points
        if r.get('missing_points'):
            missing_text = ', '.join([escape_html_for_pdf(p) for p in r['missing_points'][:5]])  # Limit to 5 points
            elements.append(Paragraph(f"<b>❌ Missing Points:</b> {missing_text}", normal_style))
        
        elements.append(Spacer(1, 0.3*inch))
    
    # Build PDF
    doc.build(elements)


# Initialize database and create default users
def init_db():
    """Initialize database and create default users."""
    with app.app_context():
        db.create_all()
        
        # Create HOD (Master) account
        hod = User.query.filter_by(email='ithod@msec.edu.in').first()
        if not hod:
            hod = User(
                email='ithod@msec.edu.in',
                password_hash=generate_password_hash('Hod@123'),
                role='hod',
                name='Head of Department'
            )
            db.session.add(hod)
        
        # Create default teacher
        teacher = User.query.filter_by(email='itstaff@gmail.com').first()
        if not teacher:
            teacher = User(
                email='itstaff@gmail.com',
                password_hash=generate_password_hash('itstaff@123'),
                role='teacher',
                name='IT Staff'
            )
            db.session.add(teacher)
        
        # Create default student
        student = User.query.filter_by(email='itstudent@gmail.com').first()
        if not student:
            student = User(
                email='itstudent@gmail.com',
                password_hash=generate_password_hash('itstudent@123'),
                role='student',
                name='IT Student'
            )
            db.session.add(student)
        
        db.session.commit()


@app.route("/", methods=["GET"])
def index():
    if current_user.is_authenticated:
        if current_user.role == 'hod':
            return redirect(url_for('hod_dashboard'))
        elif current_user.role == 'teacher':
            return redirect(url_for('teacher_dashboard'))
        else:
            return redirect(url_for('student_dashboard'))
    return redirect(url_for('login'))


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    
    if request.method == 'POST':
        email = request.form.get('email')
        password = request.form.get('password')
        
        user = User.query.filter_by(email=email).first()
        
        if user and check_password_hash(user.password_hash, password):
            login_user(user)
            flash(f'Welcome back, {user.name}!', 'success')
            if user.role == 'hod':
                return redirect(url_for('hod_dashboard'))
            elif user.role == 'teacher':
                return redirect(url_for('teacher_dashboard'))
            else:
                return redirect(url_for('student_dashboard'))
        else:
            flash('Invalid email or password.', 'error')
    
    return render_template("login.html")


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    
    if request.method == 'POST':
        password = request.form.get('password')
        name = request.form.get('name', '').strip()
        role = request.form.get('role')
        student_id = request.form.get('student_id', '').strip()  # For XX in email format
        email = request.form.get('email', '').strip()  # For teachers
        
        # Validation
        if not name:
            flash('Name is required.', 'error')
            return render_template("signup.html", role=role)
        
        if not password:
            flash('Password is required.', 'error')
            return render_template("signup.html", name=name, role=role)
        
        # Email format validation for students
        if role == 'student':
            # Validate student ID and construct email
            if not student_id or not re.match(r'^\d{2}$', student_id):
                flash('Please enter a valid 2-digit student ID (e.g., 01, 15, 99)', 'error')
                return render_template("signup.html", name=name, role=role, student_id=student_id)
            
            # Construct email: 311522205XX@msec.edu.in
            email = f'3115222050{student_id.zfill(2)}@msec.edu.in'
            
        elif role == 'teacher':
            # Teachers can use any email format
            if not email:
                flash('Email is required for teachers.', 'error')
                return render_template("signup.html", name=name, role=role)
            if not '@' in email or '.' not in email.split('@')[1]:
                flash('Please enter a valid email address.', 'error')
                return render_template("signup.html", name=name, role=role)
        else:
            flash('Please select a role.', 'error')
            return render_template("signup.html", name=name)
        
        if User.query.filter_by(email=email).first():
            flash('Email already registered. Please use a different student ID or email.', 'error')
            return render_template("signup.html", name=name, role=role, student_id=student_id if role == 'student' else '')
        
        user = User(
            email=email,
            password_hash=generate_password_hash(password),
            name=name,
            role=role
        )
        db.session.add(user)
        db.session.commit()
        
        flash('Account created successfully! Please login.', 'success')
        return redirect(url_for('login'))
    
    return render_template("signup.html")


@app.route("/logout")
@login_required
def logout():
    logout_user()
    flash('You have been logged out.', 'info')
    return redirect(url_for('login'))


@app.route("/teacher/dashboard")
@login_required
def teacher_dashboard():
    if current_user.role != 'teacher':
        flash('Access denied.', 'error')
        return redirect(url_for('student_dashboard'))
    
    # Get all students
    students = User.query.filter_by(role='student').all()
    
    # Get all evaluations
    evaluations = Evaluation.query.filter_by(teacher_id=current_user.id).order_by(Evaluation.created_at.desc()).all()
    
    # Get pending queries
    pending_queries = Query.query.filter_by(status='pending').order_by(Query.created_at.desc()).all()
    
    # Get unread notifications
    notifications = Notification.query.filter_by(user_id=current_user.id, is_read=False).order_by(Notification.created_at.desc()).limit(10).all()
    
    return render_template("teacher_dashboard.html", 
                         students=students, 
                         evaluations=evaluations,
                         pending_queries=pending_queries,
                         notifications=notifications)


@app.route("/student/dashboard")
@login_required
def student_dashboard():
    if current_user.role != 'student':
        flash('Access denied.', 'error')
        return redirect(url_for('teacher_dashboard'))
    
    # Get student's evaluations
    evaluations = Evaluation.query.filter_by(student_id=current_user.id).order_by(Evaluation.created_at.desc()).all()
    
    # Convert evaluations to serializable format for JavaScript
    evaluations_data = []
    for eval in evaluations:
        evaluations_data.append({
            'id': eval.id,
            'created_at': eval.created_at.isoformat(),
            'overall': eval.overall,
            'teacher_name': eval.teacher.name
        })
    
    # Get unread notifications
    notifications = Notification.query.filter_by(user_id=current_user.id, is_read=False).order_by(Notification.created_at.desc()).limit(10).all()
    
    return render_template("student_dashboard.html", 
                         evaluations=evaluations,
                         evaluations_data=evaluations_data,
                         notifications=notifications)


@app.route("/evaluate", methods=["POST"])
@login_required
def evaluate():
    if current_user.role != 'teacher':
        flash('Only teachers can evaluate answers.', 'error')
        return redirect(url_for('student_dashboard'))
    
    student_id = request.form.get('student_id')
    if not student_id:
        flash('Please select a student.', 'error')
        return redirect(url_for('teacher_dashboard'))
    
    student = User.query.get_or_404(student_id)
    
    image_file = request.files.get("image_file")
    answer_file = request.files.get("answer_key_file")
    answer_text = request.form.get("answer_key_text", "")

    if not image_file or not allowed_file(image_file.filename, ALLOWED_IMAGE_EXT):
        flash("Please upload a valid image file (png/jpg/jpeg).", 'error')
        return redirect(url_for('teacher_dashboard'))

    # Step 1: Extract text from image using Gemini OCR
    image_bytes = image_file.read()
    try:
        print("Extracting text from image...")
        extracted_text = call_ocr_using_gemini(image_bytes)
        print(f"Extracted text: {extracted_text[:200]}...")
    except Exception as e:
        flash(f"OCR failed: {e}", 'error')
        return redirect(url_for('teacher_dashboard'))

    # Step 2: Load answer key
    try:
        if answer_file and allowed_file(answer_file.filename, ALLOWED_JSON_EXT):
            answer_key = json.load(answer_file)
        else:
            answer_key = json.loads(answer_text) if answer_text.strip() else {}
    except Exception as e:
        flash(f"Failed to parse answer key: {e}", 'error')
        return redirect(url_for('teacher_dashboard'))

    # Step 3: Parse student answers from extracted text
    print("Parsing student answers from extracted text...")
    student_answers = parse_answers_from_text(extracted_text)
    print(f"Parsed {len(student_answers)} answers")

    # Step 4: Evaluate using text-to-text comparison (no image re-processing)
    print("Evaluating answers using text comparison...")
    results, overall, analysis = evaluate_student_answers(student_answers, answer_key)

    # Step 5: Save report data to JSON file for PDF generation
    # Convert integer keys to strings for JSON serialization
    results_str_keys = {str(k): v for k, v in results.items()}
    student_answers_str_keys = {str(k): v for k, v in student_answers.items()}
    
    report_data = {
        'extracted_text': extracted_text,
        'results': results_str_keys,
        'overall': overall,
        'analysis': {
            'strengths': [str(s) for s in analysis['strengths']],
            'weaknesses': [str(w) for w in analysis['weaknesses']],
            'suggested_improvements': analysis['suggested_improvements']
        },
        'student_answers': student_answers_str_keys
    }
    
    # Save report data to temporary JSON file
    tmp_json = tempfile.NamedTemporaryFile(delete=False, suffix=".json", mode="w", encoding="utf-8")
    json.dump(report_data, tmp_json, indent=2, default=str)
    tmp_json.close()

    # Save evaluation to database
    evaluation = Evaluation(
        student_id=student.id,
        teacher_id=current_user.id,
        extracted_text=extracted_text,
        results=json.dumps(results_str_keys, default=str),
        overall=json.dumps(overall, default=str),
        analysis=json.dumps(analysis, default=str),
        report_path=tmp_json.name
    )
    db.session.add(evaluation)
    
    # Create notification for student
    notification = Notification(
        user_id=student.id,
        type='evaluation',
        title='New Evaluation Report Available',
        message=f'Your answer sheet has been evaluated by {current_user.name}.',
        link=f'/student/evaluation/{evaluation.id}'
    )
    db.session.add(notification)
    
    db.session.commit()

    flash('Evaluation completed successfully!', 'success')
    return redirect(url_for('view_evaluation', evaluation_id=evaluation.id))


@app.route("/evaluation/<int:evaluation_id>")
@login_required
def view_evaluation(evaluation_id):
    evaluation = Evaluation.query.get_or_404(evaluation_id)
    
    # Check access permissions
    if current_user.role == 'student' and evaluation.student_id != current_user.id:
        flash('Access denied.', 'error')
        return redirect(url_for('student_dashboard'))
    elif current_user.role == 'teacher' and evaluation.teacher_id != current_user.id:
        flash('Access denied.', 'error')
        return redirect(url_for('teacher_dashboard'))
    
    # Parse JSON data
    results = json.loads(evaluation.results)
    overall = json.loads(evaluation.overall)
    analysis = json.loads(evaluation.analysis)

    return render_template("report.html", 
                         evaluation=evaluation,
                         extracted_text=evaluation.extracted_text,
                         results=results, 
                         overall=overall,
                         analysis=analysis, 
                         report_path=evaluation.report_path)


@app.route("/download/<int:evaluation_id>")
@login_required
def download(evaluation_id):
    evaluation = Evaluation.query.get_or_404(evaluation_id)
    
    # Check access permissions
    if current_user.role == 'student' and evaluation.student_id != current_user.id:
        flash('Access denied.', 'error')
        return redirect(url_for('student_dashboard'))
    elif current_user.role == 'teacher' and evaluation.teacher_id != current_user.id:
        flash('Access denied.', 'error')
        return redirect(url_for('teacher_dashboard'))
    
    if not evaluation.report_path or not os.path.exists(evaluation.report_path):
        flash("Report not found.", 'error')
        return redirect(url_for('view_evaluation', evaluation_id=evaluation_id))
    
    try:
        # Load report data from JSON file
        with open(evaluation.report_path, 'r', encoding='utf-8') as f:
            report_data = json.load(f)
        
        # Generate PDF
        pdf_path = evaluation.report_path.replace('.json', '.pdf')
        generate_pdf_report(report_data, pdf_path)
        
        # Send PDF file
        return send_file(pdf_path, as_attachment=True, download_name=f"evaluation_report_{evaluation_id}.pdf")
    except Exception as e:
        flash(f"Error generating PDF: {str(e)}", 'error')
        return redirect(url_for('view_evaluation', evaluation_id=evaluation_id))


@app.route("/query/create", methods=["POST"])
@login_required
def create_query():
    if current_user.role != 'student':
        flash('Only students can create queries.', 'error')
        return redirect(url_for('teacher_dashboard'))
    
    evaluation_id = request.form.get('evaluation_id')
    question = request.form.get('question')
    
    if not question:
        flash('Please enter your question.', 'error')
        return redirect(url_for('view_evaluation', evaluation_id=evaluation_id))
    
    evaluation = Evaluation.query.get_or_404(evaluation_id)
    
    query = Query(
        student_id=current_user.id,
        evaluation_id=evaluation_id,
        question=question,
        status='pending'
    )
    db.session.add(query)
    
    # Create notification for teacher
    notification = Notification(
        user_id=evaluation.teacher_id,
        type='query',
        title='New Query from Student',
        message=f'{current_user.name} has a question about evaluation #{evaluation_id}.',
        link=f'/teacher/query/{query.id}'
    )
    db.session.add(notification)
    
    db.session.commit()
    
    flash('Your query has been submitted. The teacher will respond soon.', 'success')
    return redirect(url_for('view_evaluation', evaluation_id=evaluation_id))


@app.route("/teacher/query/<int:query_id>")
@login_required
def view_query(query_id):
    # Allow HOD, teacher, or student to view queries
    if current_user.role not in ['hod', 'teacher', 'student']:
        flash('Access denied.', 'error')
        return redirect(url_for('index'))
    
    query = Query.query.get_or_404(query_id)
    evaluation = query.evaluation
    
    # HOD can view all queries, teachers can view their own, students can view their own
    if current_user.role == 'teacher' and evaluation.teacher_id != current_user.id:
        flash('Access denied.', 'error')
        return redirect(url_for('teacher_dashboard'))
    elif current_user.role == 'student' and query.student_id != current_user.id:
        flash('Access denied.', 'error')
        return redirect(url_for('student_dashboard'))
    
    messages = db.session.query(Message).filter_by(query_id=query_id).order_by(Message.created_at.asc()).all()
    
    return render_template("query_detail.html", query=query, evaluation=evaluation, messages=messages)


@app.route("/student/query/<int:query_id>")
@login_required
def student_view_query(query_id):
    # Allow HOD, teacher, or student to view queries
    if current_user.role not in ['hod', 'teacher', 'student']:
        flash('Access denied.', 'error')
        return redirect(url_for('index'))
    
    query = Query.query.get_or_404(query_id)
    
    # HOD can view all queries, students can view their own
    if current_user.role == 'student' and query.student_id != current_user.id:
        flash('Access denied.', 'error')
        return redirect(url_for('student_dashboard'))
    elif current_user.role == 'teacher' and query.evaluation.teacher_id != current_user.id:
        flash('Access denied.', 'error')
        return redirect(url_for('teacher_dashboard'))
    
    evaluation = query.evaluation
    messages = db.session.query(Message).filter_by(query_id=query_id).order_by(Message.created_at.asc()).all()
    
    # Mark notification as read if user came from notification (only for students)
    if current_user.role == 'student':
        notification = Notification.query.filter_by(
            user_id=current_user.id,
            link=f'/student/query/{query_id}',
            is_read=False
        ).first()
        if notification:
            notification.is_read = True
            db.session.commit()
    
    return render_template("query_detail.html", query=query, evaluation=evaluation, messages=messages)


@app.route("/query/<int:query_id>/accept", methods=["POST"])
@login_required
def accept_query(query_id):
    # Only teachers can accept queries (HOD can view but not accept)
    if current_user.role != 'teacher':
        flash('Only teachers can accept queries.', 'error')
        if current_user.role == 'hod':
            return redirect(url_for('hod_dashboard'))
        return redirect(url_for('student_dashboard'))
    
    query = Query.query.get_or_404(query_id)
    if query.evaluation.teacher_id != current_user.id:
        flash('Access denied.', 'error')
        return redirect(url_for('teacher_dashboard'))
    
    query.status = 'accepted'
    
    # Create notification for student
    notification = Notification(
        user_id=query.student_id,
        type='query',
        title='✅ Query Accepted!',
        message=f'Your query has been accepted by {current_user.name}. Click here to start chatting!',
        link=f'/student/query/{query_id}'
    )
    db.session.add(notification)
    
    db.session.commit()
    
    flash('Query accepted! The student has been notified and can now chat with you.', 'success')
    return redirect(url_for('view_query', query_id=query_id))


@app.route("/query/<int:query_id>/message", methods=["POST"])
@login_required
def send_message(query_id):
    query = Query.query.get_or_404(query_id)
    content = request.form.get('content')
    
    # HOD can view but not send messages
    if current_user.role == 'hod':
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'error': 'HOD can view but not send messages'}), 403
        flash('HOD can view queries but cannot send messages.', 'error')
        return redirect(url_for('hod_dashboard'))
    
    if not content:
        if request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return jsonify({'error': 'Message content required'}), 400
        flash('Please enter a message.', 'error')
        if current_user.role == 'teacher':
            return redirect(url_for('view_query', query_id=query_id))
        else:
            return redirect(url_for('student_view_query', query_id=query_id))
    
    # Check permissions
    if current_user.role == 'student':
        if query.student_id != current_user.id or query.status != 'accepted':
            flash('Access denied.', 'error')
            return redirect(url_for('student_dashboard'))
        receiver_id = query.evaluation.teacher_id
    else:  # teacher
        if query.evaluation.teacher_id != current_user.id or query.status != 'accepted':
            flash('Access denied.', 'error')
            return redirect(url_for('teacher_dashboard'))
        receiver_id = query.student_id
    
    message = Message(
        query_id=query_id,
        sender_id=current_user.id,
        receiver_id=receiver_id,
        content=content
    )
    db.session.add(message)
    
    # Create notification for receiver
    if current_user.role == 'teacher':
        link = f'/student/query/{query_id}'
    else:
        link = f'/teacher/query/{query_id}'
    
    notification = Notification(
        user_id=receiver_id,
        type='message',
        title='💬 New Message',
        message=f'You have a new message from {current_user.name}. Click to view and reply.',
        link=link
    )
    db.session.add(notification)
    
    db.session.commit()
    
    # Check if it's an AJAX request
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
        # AJAX request - return JSON
        return jsonify({
            'success': True,
            'message': 'Message sent successfully',
            'message_id': message.id
        })
    else:
        # Regular form submission - redirect
        if current_user.role == 'teacher':
            return redirect(url_for('view_query', query_id=query_id))
        else:
            return redirect(url_for('student_view_query', query_id=query_id))


@app.route("/query/<int:query_id>/messages")
@login_required
def get_messages(query_id):
    """Get new messages for a query (AJAX endpoint)."""
    query = Query.query.get_or_404(query_id)
    last_id = request.args.get('last_id', 0, type=int)
    
    # Check permissions - HOD can view all, others have restrictions
    if current_user.role == 'hod':
        pass  # HOD can view all
    elif current_user.role == 'student':
        if query.student_id != current_user.id:
            return jsonify({'error': 'Access denied'}), 403
    else:  # teacher
        if query.evaluation.teacher_id != current_user.id:
            return jsonify({'error': 'Access denied'}), 403
    
    # Get messages after last_id
    messages = db.session.query(Message).filter(
        Message.query_id == query_id,
        Message.id > last_id
    ).order_by(Message.created_at.asc()).all()
    
    messages_data = []
    for msg in messages:
        sender = db.session.get(User, msg.sender_id)
        messages_data.append({
            'id': msg.id,
            'sender_id': msg.sender_id,
            'sender_name': sender.name if sender else 'Unknown',
            'content': msg.content,
            'created_at': msg.created_at.strftime('%Y-%m-%d %H:%M')
        })
    
    return jsonify({'messages': messages_data})


@app.route("/notifications/mark_read_by_link", methods=["POST"])
@login_required
def mark_notification_read_by_link():
    """Mark notification as read by link."""
    data = request.get_json()
    link = data.get('link')
    
    if link:
        notifications = Notification.query.filter_by(
            user_id=current_user.id,
            link=link,
            is_read=False
        ).all()
        
        for notification in notifications:
            notification.is_read = True
        
        db.session.commit()
    
    return jsonify({'success': True})


@app.route("/evaluation/<int:evaluation_id>/edit", methods=["GET", "POST"])
@login_required
def edit_evaluation(evaluation_id):
    if current_user.role != 'teacher':
        flash('Only teachers can edit evaluations.', 'error')
        return redirect(url_for('student_dashboard'))
    
    evaluation = Evaluation.query.get_or_404(evaluation_id)
    if evaluation.teacher_id != current_user.id:
        flash('Access denied.', 'error')
        return redirect(url_for('teacher_dashboard'))
    
    if request.method == 'POST':
        # Update results
        results = json.loads(evaluation.results)
        overall = json.loads(evaluation.overall)
        
        # Get updated scores from form
        for key in results.keys():
            new_score = request.form.get(f'score_{key}')
            if new_score:
                results[key]['score'] = float(new_score)
        
        # Recalculate overall
        total_marks = sum(float(r['marks']) for r in results.values())
        gained_marks = sum(float(r['score']) for r in results.values())
        overall['total_marks'] = round(total_marks, 2)
        overall['gained_marks'] = round(gained_marks, 2)
        overall['percentage'] = round((gained_marks / total_marks * 100) if total_marks > 0 else 0, 2)
        
        # Update analysis
        analysis = json.loads(evaluation.analysis)
        strengths = []
        weaknesses = []
        for q, r in results.items():
            percentage = (r['score'] / r['marks'] * 100) if r['marks'] > 0 else 0
            if percentage >= 75:
                strengths.append(int(q))
            else:
                weaknesses.append(int(q))
        analysis['strengths'] = strengths
        analysis['weaknesses'] = weaknesses
        
        # Save updated data
        evaluation.results = json.dumps(results, default=str)
        evaluation.overall = json.dumps(overall, default=str)
        analysis['suggested_improvements'] = analysis.get('suggested_improvements', [])
        evaluation.analysis = json.dumps(analysis, default=str)
        evaluation.updated_at = datetime.utcnow()
        
        # Update JSON file
        report_data = {
            'extracted_text': evaluation.extracted_text,
            'results': results,
            'overall': overall,
            'analysis': analysis
        }
        with open(evaluation.report_path, 'w', encoding='utf-8') as f:
            json.dump(report_data, f, indent=2, default=str)
        
        # Create notification for student
        notification = Notification(
            user_id=evaluation.student_id,
            type='evaluation',
            title='Evaluation Updated',
            message=f'Your evaluation report has been updated by {current_user.name}.',
            link=f'/student/evaluation/{evaluation_id}'
        )
        db.session.add(notification)
        
        db.session.commit()
        
        flash('Evaluation updated successfully!', 'success')
        return redirect(url_for('view_evaluation', evaluation_id=evaluation_id))
    
    # GET request - show edit form
    results = json.loads(evaluation.results)
    overall = json.loads(evaluation.overall)
    analysis = json.loads(evaluation.analysis)
    
    return render_template("edit_evaluation.html",
                         evaluation=evaluation,
                         results=results,
                         overall=overall,
                         analysis=analysis)


@app.route("/notifications/mark_read/<int:notification_id>")
@login_required
def mark_notification_read(notification_id):
    notification = Notification.query.get_or_404(notification_id)
    if notification.user_id != current_user.id:
        flash('Access denied.', 'error')
        return redirect(url_for('index'))
    
    notification.is_read = True
    db.session.commit()
    
    return jsonify({'success': True})


@app.route("/notifications/count")
@login_required
def notification_count():
    count = Notification.query.filter_by(user_id=current_user.id, is_read=False).count()
    return jsonify({'count': count})


@app.route("/hod/dashboard")
@login_required
def hod_dashboard():
    if current_user.role != 'hod':
        flash('Access denied. HOD access only.', 'error')
        if current_user.role == 'teacher':
            return redirect(url_for('teacher_dashboard'))
        else:
            return redirect(url_for('student_dashboard'))
    
    # Get statistics
    total_teachers = User.query.filter_by(role='teacher').count()
    total_students = User.query.filter_by(role='student').count()
    total_evaluations = Evaluation.query.count()
    total_queries = Query.query.count()
    pending_queries = Query.query.filter_by(status='pending').count()
    
    # Get all evaluations with details
    all_evaluations = Evaluation.query.order_by(Evaluation.created_at.desc()).all()
    
    # Get teacher-student evaluation mapping
    teacher_student_map = {}
    for eval in all_evaluations:
        teacher_name = eval.teacher.name
        student_name = eval.student.name
        if teacher_name not in teacher_student_map:
            teacher_student_map[teacher_name] = {}
        if student_name not in teacher_student_map[teacher_name]:
            teacher_student_map[teacher_name][student_name] = []
        
        overall = json.loads(eval.overall)
        teacher_student_map[teacher_name][student_name].append({
            'id': eval.id,
            'percentage': overall['percentage'],
            'total_marks': overall['total_marks'],
            'gained_marks': overall['gained_marks'],
            'date': eval.created_at.strftime('%Y-%m-%d')
        })
    
    # Performance statistics
    performance_data = []
    for eval in all_evaluations:
        overall = json.loads(eval.overall)
        performance_data.append({
            'student': eval.student.name,
            'teacher': eval.teacher.name,
            'percentage': overall['percentage'],
            'date': eval.created_at
        })
    
    # Get recent activity
    recent_evaluations = all_evaluations[:10]
    recent_queries = Query.query.order_by(Query.created_at.desc()).limit(10).all()
    
    # Teacher performance stats
    teacher_stats = {}
    for teacher in User.query.filter_by(role='teacher').all():
        teacher_evals = Evaluation.query.filter_by(teacher_id=teacher.id).all()
        if teacher_evals:
            total_percentage = sum(json.loads(e.overall)['percentage'] for e in teacher_evals)
            avg_percentage = total_percentage / len(teacher_evals)
            teacher_stats[teacher.name] = {
                'total_evaluations': len(teacher_evals),
                'avg_percentage': round(avg_percentage, 2),
                'students_evaluated': len(set(e.student_id for e in teacher_evals))
            }
    
    # Student performance stats
    student_stats = {}
    for student in User.query.filter_by(role='student').all():
        student_evals = Evaluation.query.filter_by(student_id=student.id).all()
        if student_evals:
            total_percentage = sum(json.loads(e.overall)['percentage'] for e in student_evals)
            avg_percentage = total_percentage / len(student_evals)
            student_stats[student.name] = {
                'total_evaluations': len(student_evals),
                'avg_percentage': round(avg_percentage, 2),
                'best_score': max(json.loads(e.overall)['percentage'] for e in student_evals),
                'worst_score': min(json.loads(e.overall)['percentage'] for e in student_evals)
            }
    
    # Get all teachers and students for template
    all_teachers = User.query.filter_by(role='teacher').all()
    all_students = User.query.filter_by(role='student').all()
    
    return render_template("hod_dashboard.html",
                         total_teachers=total_teachers,
                         total_students=total_students,
                         total_evaluations=total_evaluations,
                         total_queries=total_queries,
                         pending_queries=pending_queries,
                         teacher_student_map=teacher_student_map,
                         performance_data=performance_data,
                         recent_evaluations=recent_evaluations,
                         recent_queries=recent_queries,
                         teacher_stats=teacher_stats,
                         student_stats=student_stats,
                         all_teachers=all_teachers,
                         all_students=all_students)


def export_hod_dashboard_pdf():
    """Export HOD dashboard data to PDF with graphs."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.lib import colors
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, Image
    from reportlab.lib.enums import TA_CENTER, TA_LEFT
    import matplotlib
    matplotlib.use('Agg')  # Non-interactive backend
    import matplotlib.pyplot as plt
    import matplotlib.patches as mpatches
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    
    # Get all data
    total_teachers = User.query.filter_by(role='teacher').count()
    total_students = User.query.filter_by(role='student').count()
    total_evaluations = Evaluation.query.count()
    total_queries = Query.query.count()
    pending_queries = Query.query.filter_by(status='pending').count()
    
    # Get performance data for charts
    all_evaluations = Evaluation.query.order_by(Evaluation.created_at.desc()).all()
    performance_data = []
    for eval in all_evaluations:
        overall = json.loads(eval.overall)
        performance_data.append({
            'student': eval.student.name,
            'teacher': eval.teacher.name,
            'percentage': overall['percentage'],
            'date': eval.created_at
        })
    
    # Get teacher stats
    teacher_stats = {}
    for teacher in User.query.filter_by(role='teacher').all():
        teacher_evals = Evaluation.query.filter_by(teacher_id=teacher.id).all()
        if teacher_evals:
            total_percentage = sum(json.loads(e.overall)['percentage'] for e in teacher_evals)
            avg_percentage = total_percentage / len(teacher_evals)
            teacher_stats[teacher.name] = {
                'total_evaluations': len(teacher_evals),
                'avg_percentage': round(avg_percentage, 2),
                'students_evaluated': len(set(e.student_id for e in teacher_evals))
            }
    
    # Get student stats
    student_stats = {}
    for student in User.query.filter_by(role='student').all():
        student_evals = Evaluation.query.filter_by(student_id=student.id).all()
        if student_evals:
            total_percentage = sum(json.loads(e.overall)['percentage'] for e in student_evals)
            avg_percentage = total_percentage / len(student_evals)
            student_stats[student.name] = {
                'total_evaluations': len(student_evals),
                'avg_percentage': round(avg_percentage, 2),
                'best_score': max(json.loads(e.overall)['percentage'] for e in student_evals),
                'worst_score': min(json.loads(e.overall)['percentage'] for e in student_evals)
            }
    
    # Create PDF in memory
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, topMargin=0.5*inch, bottomMargin=0.5*inch)
    elements = []
    
    # Styles
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        'CustomTitle',
        parent=styles['Heading1'],
        fontSize=24,
        textColor=colors.HexColor('#667eea'),
        spaceAfter=30,
        alignment=TA_CENTER
    )
    heading_style = ParagraphStyle(
        'CustomHeading',
        parent=styles['Heading2'],
        fontSize=16,
        textColor=colors.HexColor('#333333'),
        spaceAfter=12
    )
    
    # Title
    elements.append(Paragraph("HOD Dashboard - Complete Report", title_style))
    elements.append(Spacer(1, 0.3*inch))
    
    # Summary Statistics
    elements.append(Paragraph("Summary Statistics", heading_style))
    summary_data = [
        ['Metric', 'Value'],
        ['Total Teachers', str(total_teachers)],
        ['Total Students', str(total_students)],
        ['Total Evaluations', str(total_evaluations)],
        ['Total Queries', str(total_queries)],
        ['Pending Queries', str(pending_queries)]
    ]
    summary_table = Table(summary_data, colWidths=[3*inch, 2*inch])
    summary_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#667eea')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 12),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, 1), (-1, -1), colors.beige),
        ('GRID', (0, 0), (-1, -1), 1, colors.grey)
    ]))
    elements.append(summary_table)
    elements.append(Spacer(1, 0.3*inch))
    
    # Generate and add charts
    # Chart 1: Performance Distribution (Doughnut/Pie)
    percentages = [p['percentage'] for p in performance_data]
    performance_ranges = {
        'Excellent (≥75%)': len([p for p in percentages if p >= 75]),
        'Good (50-74%)': len([p for p in percentages if p >= 50 and p < 75]),
        'Average (25-49%)': len([p for p in percentages if p >= 25 and p < 50]),
        'Poor (<25%)': len([p for p in percentages if p < 25])
    }
    
    fig1, ax1 = plt.subplots(figsize=(6, 6))
    colors_pie = ['#4caf50', '#2196f3', '#ff9800', '#f44336']
    ax1.pie(performance_ranges.values(), labels=performance_ranges.keys(), autopct='%1.1f%%',
            colors=colors_pie, startangle=90, textprops={'fontsize': 10})
    ax1.set_title('Performance Distribution', fontsize=14, fontweight='bold', pad=20)
    chart1_buffer = BytesIO()
    plt.savefig(chart1_buffer, format='png', dpi=100, bbox_inches='tight')
    plt.close(fig1)
    chart1_buffer.seek(0)
    chart1_img = Image(chart1_buffer, width=5*inch, height=5*inch)
    elements.append(Paragraph("Performance Distribution Chart", heading_style))
    elements.append(chart1_img)
    elements.append(Spacer(1, 0.2*inch))
    elements.append(PageBreak())
    
    # Chart 2: Teacher Evaluation Activity (Bar Chart)
    if teacher_stats:
        teacher_names = list(teacher_stats.keys())[:10]  # Top 10
        teacher_evals = [teacher_stats[name]['total_evaluations'] for name in teacher_names]
        
        fig2, ax2 = plt.subplots(figsize=(8, 5))
        bars = ax2.bar(range(len(teacher_names)), teacher_evals, color='#667eea', edgecolor='#764ba2', linewidth=1.5)
        ax2.set_xlabel('Teachers', fontsize=11, fontweight='bold')
        ax2.set_ylabel('Number of Evaluations', fontsize=11, fontweight='bold')
        ax2.set_title('Teacher Evaluation Activity', fontsize=14, fontweight='bold', pad=15)
        ax2.set_xticks(range(len(teacher_names)))
        ax2.set_xticklabels(teacher_names, rotation=45, ha='right', fontsize=9)
        ax2.grid(axis='y', alpha=0.3, linestyle='--')
        ax2.set_axisbelow(True)
        
        # Add value labels on bars
        for i, (bar, val) in enumerate(zip(bars, teacher_evals)):
            height = bar.get_height()
            ax2.text(bar.get_x() + bar.get_width()/2., height,
                    f'{int(val)}', ha='center', va='bottom', fontsize=9, fontweight='bold')
        
        chart2_buffer = BytesIO()
        plt.savefig(chart2_buffer, format='png', dpi=100, bbox_inches='tight')
        plt.close(fig2)
        chart2_buffer.seek(0)
        chart2_img = Image(chart2_buffer, width=7*inch, height=4.5*inch)
        elements.append(chart2_img)
        elements.append(Spacer(1, 0.2*inch))
        elements.append(PageBreak())
    
    # Chart 3: Student Performance Trend (Line Chart)
    if student_stats:
        student_names = list(student_stats.keys())[:10]  # Top 10
        student_averages = [student_stats[name]['avg_percentage'] for name in student_names]
        
        fig3, ax3 = plt.subplots(figsize=(8, 5))
        ax3.plot(range(len(student_names)), student_averages, marker='o', linewidth=2.5,
                markersize=8, color='#667eea', markerfacecolor='#764ba2', markeredgecolor='white', markeredgewidth=2)
        ax3.fill_between(range(len(student_names)), student_averages, alpha=0.3, color='#667eea')
        ax3.set_xlabel('Students', fontsize=11, fontweight='bold')
        ax3.set_ylabel('Average Score %', fontsize=11, fontweight='bold')
        ax3.set_title('Top 10 Students - Average Performance Trend', fontsize=14, fontweight='bold', pad=15)
        ax3.set_xticks(range(len(student_names)))
        ax3.set_xticklabels(student_names, rotation=45, ha='right', fontsize=9)
        ax3.set_ylim(0, 100)
        ax3.grid(True, alpha=0.3, linestyle='--')
        ax3.set_axisbelow(True)
        
        # Add value labels on points
        for i, (x, y) in enumerate(zip(range(len(student_names)), student_averages)):
            ax3.text(x, y + 3, f'{y:.1f}%', ha='center', va='bottom', fontsize=8, fontweight='bold')
        
        chart3_buffer = BytesIO()
        plt.savefig(chart3_buffer, format='png', dpi=100, bbox_inches='tight')
        plt.close(fig3)
        chart3_buffer.seek(0)
        chart3_img = Image(chart3_buffer, width=7*inch, height=4.5*inch)
        elements.append(chart3_img)
        elements.append(Spacer(1, 0.2*inch))
        elements.append(PageBreak())
    
    # Chart 4: Score Distribution Histogram
    if percentages:
        fig4, ax4 = plt.subplots(figsize=(8, 5))
        ax4.hist(percentages, bins=20, color='#667eea', edgecolor='#764ba2', linewidth=1.5, alpha=0.7)
        ax4.set_xlabel('Score Percentage', fontsize=11, fontweight='bold')
        ax4.set_ylabel('Frequency', fontsize=11, fontweight='bold')
        ax4.set_title('Score Distribution Histogram', fontsize=14, fontweight='bold', pad=15)
        ax4.set_xlim(0, 100)
        ax4.grid(axis='y', alpha=0.3, linestyle='--')
        ax4.set_axisbelow(True)
        
        chart4_buffer = BytesIO()
        plt.savefig(chart4_buffer, format='png', dpi=100, bbox_inches='tight')
        plt.close(fig4)
        chart4_buffer.seek(0)
        chart4_img = Image(chart4_buffer, width=7*inch, height=4.5*inch)
        elements.append(chart4_img)
        elements.append(Spacer(1, 0.2*inch))
        elements.append(PageBreak())
    
    elements.append(PageBreak())
    
    # All Evaluations
    elements.append(Paragraph("All Evaluations", heading_style))
    evaluations = Evaluation.query.order_by(Evaluation.created_at.desc()).all()
    eval_data = [['ID', 'Student', 'Teacher', 'Score %', 'Marks', 'Date']]
    
    for eval in evaluations[:50]:  # Limit to 50 for PDF
        overall = json.loads(eval.overall)
        eval_data.append([
            str(eval.id),
            eval.student.name[:20],
            eval.teacher.name[:20],
            f"{overall['percentage']:.1f}%",
            f"{overall['gained_marks']}/{overall['total_marks']}",
            eval.created_at.strftime('%Y-%m-%d')
        ])
    
    eval_table = Table(eval_data, colWidths=[0.5*inch, 1.5*inch, 1.5*inch, 1*inch, 1*inch, 1*inch])
    eval_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#667eea')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 10),
        ('FONTSIZE', (0, 1), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, 1), (-1, -1), colors.white),
        ('GRID', (0, 0), (-1, -1), 1, colors.grey),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.beige])
    ]))
    elements.append(eval_table)
    elements.append(Spacer(1, 0.2*inch))
    elements.append(Paragraph(f"<i>Showing first 50 of {len(evaluations)} evaluations</i>", styles['Normal']))
    elements.append(PageBreak())
    
    # Teacher Performance
    elements.append(Paragraph("Teacher Performance", heading_style))
    teachers = User.query.filter_by(role='teacher').all()
    teacher_data = [['Teacher', 'Email', 'Evaluations', 'Students', 'Avg Score %']]
    
    for teacher in teachers:
        teacher_evals = Evaluation.query.filter_by(teacher_id=teacher.id).all()
        if teacher_evals:
            total_percentage = sum(json.loads(e.overall)['percentage'] for e in teacher_evals)
            avg_percentage = total_percentage / len(teacher_evals)
            students_count = len(set(e.student_id for e in teacher_evals))
        else:
            avg_percentage = 0
            students_count = 0
        
        teacher_data.append([
            teacher.name[:25],
            teacher.email[:30],
            str(len(teacher_evals)),
            str(students_count),
            f"{avg_percentage:.1f}%"
        ])
    
    teacher_table = Table(teacher_data, colWidths=[1.5*inch, 2*inch, 1*inch, 1*inch, 1*inch])
    teacher_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#667eea')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 10),
        ('FONTSIZE', (0, 1), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, 1), (-1, -1), colors.white),
        ('GRID', (0, 0), (-1, -1), 1, colors.grey),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.beige])
    ]))
    elements.append(teacher_table)
    elements.append(PageBreak())
    
    # Student Performance
    elements.append(Paragraph("Student Performance", heading_style))
    students = User.query.filter_by(role='student').all()
    student_data = [['Student', 'Email', 'Evaluations', 'Avg Score %', 'Best', 'Worst']]
    
    for student in students:
        student_evals = Evaluation.query.filter_by(student_id=student.id).all()
        if student_evals:
            percentages = [json.loads(e.overall)['percentage'] for e in student_evals]
            avg_percentage = sum(percentages) / len(percentages)
            best_score = max(percentages)
            worst_score = min(percentages)
        else:
            avg_percentage = 0
            best_score = 0
            worst_score = 0
        
        student_data.append([
            student.name[:25],
            student.email[:30],
            str(len(student_evals)),
            f"{avg_percentage:.1f}%",
            f"{best_score:.1f}%",
            f"{worst_score:.1f}%"
        ])
    
    student_table = Table(student_data, colWidths=[1.5*inch, 2*inch, 1*inch, 1*inch, 0.8*inch, 0.8*inch])
    student_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#667eea')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 10),
        ('FONTSIZE', (0, 1), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, 1), (-1, -1), colors.white),
        ('GRID', (0, 0), (-1, -1), 1, colors.grey),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.beige])
    ]))
    elements.append(student_table)
    elements.append(PageBreak())
    
    # Queries
    elements.append(Paragraph("Queries & Messages", heading_style))
    queries = Query.query.order_by(Query.created_at.desc()).all()
    query_data = [['ID', 'Student', 'Teacher', 'Status', 'Messages', 'Date']]
    
    for query in queries[:50]:  # Limit to 50
        msg_count = db.session.query(Message).filter_by(query_id=query.id).count()
        query_data.append([
            str(query.id),
            query.student.name[:20],
            query.evaluation.teacher.name[:20],
            query.status.title(),
            str(msg_count),
            query.created_at.strftime('%Y-%m-%d')
        ])
    
    query_table = Table(query_data, colWidths=[0.5*inch, 1.5*inch, 1.5*inch, 1*inch, 1*inch, 1*inch])
    query_table.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#667eea')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('ALIGN', (0, 0), (-1, -1), 'CENTER'),
        ('FONTNAME', (0, 0), (-1, 0), 'Helvetica-Bold'),
        ('FONTSIZE', (0, 0), (-1, 0), 10),
        ('FONTSIZE', (0, 1), (-1, -1), 8),
        ('BOTTOMPADDING', (0, 0), (-1, 0), 12),
        ('BACKGROUND', (0, 1), (-1, -1), colors.white),
        ('GRID', (0, 0), (-1, -1), 1, colors.grey),
        ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.beige])
    ]))
    elements.append(query_table)
    elements.append(Spacer(1, 0.2*inch))
    elements.append(Paragraph(f"<i>Showing first 50 of {len(queries)} queries</i>", styles['Normal']))
    
    # Build PDF
    doc.build(elements)
    buffer.seek(0)
    
    filename = f"hod_dashboard_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"
    return send_file(buffer, as_attachment=True, download_name=filename, mimetype='application/pdf')


@app.route("/hod/dashboard/export")
@login_required
def export_hod_dashboard():
    """Export HOD dashboard data to Excel or PDF."""
    if current_user.role != 'hod':
        flash('Access denied.', 'error')
        return redirect(url_for('index'))
    
    export_format = request.args.get('format', 'excel')  # 'excel' or 'pdf'
    
    if export_format == 'pdf':
        return export_hod_dashboard_pdf()
    
    # Excel export (existing code)
    
    # Create workbook
    wb = Workbook()
    wb.remove(wb.active)  # Remove default sheet
    
    # Style definitions
    header_fill = PatternFill(start_color="667eea", end_color="764ba2", fill_type="solid")
    header_font = Font(bold=True, color="FFFFFF", size=12)
    border = Border(
        left=Side(style='thin'),
        right=Side(style='thin'),
        top=Side(style='thin'),
        bottom=Side(style='thin')
    )
    
    # Sheet 1: Summary Statistics
    ws_summary = wb.create_sheet("Summary Statistics")
    ws_summary.append(["HOD Dashboard - Summary Statistics"])
    ws_summary.append([])
    
    stats = [
        ["Metric", "Value"],
        ["Total Teachers", User.query.filter_by(role='teacher').count()],
        ["Total Students", User.query.filter_by(role='student').count()],
        ["Total Evaluations", Evaluation.query.count()],
        ["Total Queries", Query.query.count()],
        ["Pending Queries", Query.query.filter_by(status='pending').count()],
    ]
    
    for row in stats:
        ws_summary.append(row)
    
    # Format header
    for cell in ws_summary[3]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
        cell.border = border
    
    # Sheet 2: All Evaluations
    ws_evaluations = wb.create_sheet("All Evaluations")
    headers = ["ID", "Student Name", "Student Email", "Teacher Name", "Total Marks", 
               "Gained Marks", "Percentage", "Date"]
    ws_evaluations.append(headers)
    
    evaluations = Evaluation.query.order_by(Evaluation.created_at.desc()).all()
    for eval in evaluations:
        overall = json.loads(eval.overall)
        ws_evaluations.append([
            eval.id,
            eval.student.name,
            eval.student.email,
            eval.teacher.name,
            overall['total_marks'],
            overall['gained_marks'],
            overall['percentage'],
            eval.created_at.strftime('%Y-%m-%d %H:%M')
        ])
    
    # Format evaluations sheet
    for cell in ws_evaluations[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
        cell.border = border
    
    for row in ws_evaluations.iter_rows(min_row=2, max_row=ws_evaluations.max_row):
        for cell in row:
            cell.border = border
            if cell.column == 7:  # Percentage column
                if cell.value and cell.value >= 75:
                    cell.fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
                elif cell.value and cell.value < 50:
                    cell.fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
    
    # Sheet 3: Teacher Performance
    ws_teachers = wb.create_sheet("Teacher Performance")
    headers = ["Teacher Name", "Email", "Total Evaluations", "Students Evaluated", "Average Score %"]
    ws_teachers.append(headers)
    
    for teacher in User.query.filter_by(role='teacher').all():
        teacher_evals = Evaluation.query.filter_by(teacher_id=teacher.id).all()
        if teacher_evals:
            total_percentage = sum(json.loads(e.overall)['percentage'] for e in teacher_evals)
            avg_percentage = total_percentage / len(teacher_evals)
            students_count = len(set(e.student_id for e in teacher_evals))
        else:
            avg_percentage = 0
            students_count = 0
        
        ws_teachers.append([
            teacher.name,
            teacher.email,
            len(teacher_evals),
            students_count,
            round(avg_percentage, 2)
        ])
    
    # Format teachers sheet
    for cell in ws_teachers[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
        cell.border = border
    
    for row in ws_teachers.iter_rows(min_row=2, max_row=ws_teachers.max_row):
        for cell in row:
            cell.border = border
    
    # Sheet 4: Student Performance
    ws_students = wb.create_sheet("Student Performance")
    headers = ["Student Name", "Email", "Total Evaluations", "Average Score %", "Best Score", "Worst Score"]
    ws_students.append(headers)
    
    for student in User.query.filter_by(role='student').all():
        student_evals = Evaluation.query.filter_by(student_id=student.id).all()
        if student_evals:
            percentages = [json.loads(e.overall)['percentage'] for e in student_evals]
            avg_percentage = sum(percentages) / len(percentages)
            best_score = max(percentages)
            worst_score = min(percentages)
        else:
            avg_percentage = 0
            best_score = 0
            worst_score = 0
        
        ws_students.append([
            student.name,
            student.email,
            len(student_evals),
            round(avg_percentage, 2),
            round(best_score, 2),
            round(worst_score, 2)
        ])
    
    # Format students sheet
    for cell in ws_students[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
        cell.border = border
    
    for row in ws_students.iter_rows(min_row=2, max_row=ws_students.max_row):
        for cell in row:
            cell.border = border
            if cell.column == 4:  # Average Score column
                if cell.value and cell.value >= 75:
                    cell.fill = PatternFill(start_color="C6EFCE", end_color="C6EFCE", fill_type="solid")
                elif cell.value and cell.value < 50:
                    cell.fill = PatternFill(start_color="FFC7CE", end_color="FFC7CE", fill_type="solid")
    
    # Sheet 5: Queries & Messages
    ws_queries = wb.create_sheet("Queries & Messages")
    headers = ["Query ID", "Student", "Teacher", "Question", "Status", "Date", "Messages Count"]
    ws_queries.append(headers)
    
    queries = Query.query.order_by(Query.created_at.desc()).all()
    for query in queries:
        messages_count = db.session.query(Message).filter_by(query_id=query.id).count()
        ws_queries.append([
            query.id,
            query.student.name,
            query.evaluation.teacher.name,
            query.question[:50] + ('...' if len(query.question) > 50 else ''),
            query.status,
            query.created_at.strftime('%Y-%m-%d %H:%M'),
            messages_count
        ])
    
    # Format queries sheet
    for cell in ws_queries[1]:
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
        cell.border = border
    
    for row in ws_queries.iter_rows(min_row=2, max_row=ws_queries.max_row):
        for cell in row:
            cell.border = border
    
    # Auto-adjust column widths
    for ws in wb.worksheets:
        for column in ws.columns:
            max_length = 0
            column_letter = column[0].column_letter
            for cell in column:
                try:
                    if len(str(cell.value)) > max_length:
                        max_length = len(str(cell.value))
                except:
                    pass
            adjusted_width = min(max_length + 2, 50)
            ws.column_dimensions[column_letter].width = adjusted_width
    
    # Save to BytesIO
    output = BytesIO()
    wb.save(output)
    output.seek(0)
    
    filename = f"hod_dashboard_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
    return send_file(output, as_attachment=True, download_name=filename, mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@app.route("/hod/users")
@login_required
def hod_users():
    """View all users in the system."""
    if current_user.role != 'hod':
        flash('Access denied.', 'error')
        return redirect(url_for('index'))
    
    teachers = User.query.filter_by(role='teacher').order_by(User.name).all()
    students = User.query.filter_by(role='student').order_by(User.name).all()
    
    # Get evaluation and query counts for each user
    teacher_data = []
    for teacher in teachers:
        eval_count = Evaluation.query.filter_by(teacher_id=teacher.id).count()
        teacher_data.append({'teacher': teacher, 'eval_count': eval_count})
    
    student_data = []
    for student in students:
        eval_count = Evaluation.query.filter_by(student_id=student.id).count()
        query_count = Query.query.filter_by(student_id=student.id).count()
        student_data.append({'student': student, 'eval_count': eval_count, 'query_count': query_count})
    
    return render_template("hod_users.html", teacher_data=teacher_data, student_data=student_data)


@app.route("/hod/evaluations")
@login_required
def hod_all_evaluations():
    """View all evaluations in the system."""
    if current_user.role != 'hod':
        flash('Access denied.', 'error')
        return redirect(url_for('index'))
    
    evaluations = Evaluation.query.order_by(Evaluation.created_at.desc()).all()
    
    return render_template("hod_evaluations.html", evaluations=evaluations)


@app.route("/hod/queries")
@login_required
def hod_all_queries():
    """View all queries in the system."""
    if current_user.role != 'hod':
        flash('Access denied.', 'error')
        return redirect(url_for('index'))
    
    queries = Query.query.order_by(Query.created_at.desc()).all()
    
    # Get message counts for each query
    query_data = []
    for query in queries:
        msg_count = db.session.query(Message).filter_by(query_id=query.id).count()
        query_data.append({'query': query, 'msg_count': msg_count})
    
    return render_template("hod_queries.html", query_data=query_data)


if __name__ == "__main__":
    init_db()
    app.run(debug=True, port=5000)