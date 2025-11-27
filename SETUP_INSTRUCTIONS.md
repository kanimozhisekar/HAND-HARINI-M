# AI Answer Evaluator - Setup Instructions

## Features Implemented

✅ **Authentication System**
- Login/Signup with role-based access
- Default users:
  - Teacher: `itstaff@gmail.com` / `itstaff@123`
  - Student: `itstudent@gmail.com` / `itstudent@123`

✅ **Teacher Features**
- Dashboard with student management
- Evaluate answer sheets (upload image + answer key)
- View all evaluations
- View pending queries with notifications
- Accept queries and chat with students
- Edit evaluation results (updates reflect in student portal)
- Download PDF reports

✅ **Student Features**
- Dashboard with analytics visualization (Chart.js)
- View evaluation reports
- Request queries/doubts about evaluations
- Chat with teachers (after query acceptance)
- View and download PDF reports
- Real-time notifications

✅ **Notification System**
- Real-time notifications for queries, messages, and evaluation updates
- Notification badge in navbar
- Auto-updates every 30 seconds

✅ **Chat/Query System**
- Students can submit queries about evaluations
- Teachers receive notifications
- Teachers can accept queries to enable chat
- Both can send messages with notifications

## Installation

1. **Install Dependencies:**
```bash
pip install -r requirements.txt
```

2. **Run the Application:**
```bash
python app.py
```

3. **Access the Application:**
- Open browser: `http://localhost:5000`
- You'll be redirected to login page

## Database

The application uses SQLite database (`evaluation_system.db`) which will be created automatically on first run.

Default users are created automatically:
- Teacher: itstaff@gmail.com / itstaff@123
- Student: itstudent@gmail.com / itstudent@123

## Usage Flow

### For Teachers:
1. Login with teacher credentials
2. Select a student from dropdown
3. Upload answer sheet image
4. Provide answer key (JSON file or text)
5. Click "Evaluate Answers"
6. View results and edit if needed
7. Respond to student queries from dashboard

### For Students:
1. Login with student credentials
2. View dashboard with analytics
3. Click on any evaluation to view detailed report
4. Ask questions about evaluations
5. Chat with teacher after query is accepted
6. Download PDF reports

## File Structure

```
hand/
├── app.py                 # Main application file
├── requirements.txt       # Python dependencies
├── evaluation_system.db  # SQLite database (auto-created)
├── templates/
│   ├── base.html         # Base template
│   ├── login.html        # Login page
│   ├── signup.html       # Signup page
│   ├── teacher_dashboard.html  # Teacher dashboard
│   ├── student_dashboard.html  # Student dashboard
│   ├── report.html       # Evaluation report view
│   ├── edit_evaluation.html   # Edit evaluation form
│   └── query_detail.html      # Query/chat interface
└── SETUP_INSTRUCTIONS.md # This file
```

## Notes

- PDF reports are generated on-demand when download is clicked
- Notifications update automatically every 30 seconds
- All evaluation data is stored in database
- Teachers can edit results which automatically updates student view
- Chart.js is loaded from CDN for analytics visualization

## Troubleshooting

If you encounter any issues:
1. Make sure all dependencies are installed
2. Check that the database file is created
3. Verify Flask-Login and Flask-SQLAlchemy are installed
4. Check browser console for JavaScript errors

Enjoy using the AI Answer Evaluator! 🎓
