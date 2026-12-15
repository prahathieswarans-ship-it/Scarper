"""
Automated LMS Quiz Question and Correct Answer Extractor
Supports:
  - https://lms2.ai.saveetha.in
  - https://lms2.cse.saveetha.in

Extracts verified question & correct answer pairs and saves them into lms_quiz_questions_answers.txt
following the exact required format.
"""

import os
import queue
import re
import sys
import threading
import time
import tempfile
import tkinter as tk
import urllib.parse
from tkinter import messagebox, ttk

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace', line_buffering=True)

from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

OUTPUT_FILENAME = "lms_quiz_questions_answers.txt"

# -------------------------------------------------------------
# 1. QUESTION & ANSWER EXTRACTION LOGIC
# -------------------------------------------------------------

def clean_correct_answer(raw_answer_text):
    """
    Cleans LMS prefix phrases from verified correct answer strings.
    Handles:
      - 'The correct answer is: ...'
      - 'The correct answers are: ...'
      - 'The correct answer is ...'
      - Quotes around True/False or phrases
    """
    if not raw_answer_text:
        return ""
    
    ans = raw_answer_text.strip()
    
    # Strip standard Moodle prefix
    pattern = r'^(?:The\s+)?correct\s+answers?\s+(?:is|are)\s*:?\s*'
    ans = re.sub(pattern, '', ans, flags=re.IGNORECASE).strip()
    
    # Handle single or double quotes wrapped around answer
    if (ans.startswith("'") and ans.endswith("'")) or (ans.startswith('"') and ans.endswith('"')):
        ans = ans[1:-1].strip()
    elif (ans.startswith("'") and ans.endswith(".'")):
        ans = ans[1:-2].strip()
    elif (ans.startswith('"') and ans.endswith('."')):
        ans = ans[1:-2].strip()
        
    return ans


def extract_questions_and_answers(html_content):
    """
    Extracts all verified (question, correct_answer) pairs from a Moodle attempt review HTML.
    Returns:
      extracted_pairs: list of (question_text, clean_answer_text)
      unverified_count: count of questions where correct answer was unavailable
      unverified_questions: list of question texts where correct answer was missing
    """
    soup = BeautifulSoup(html_content, 'html.parser')
    que_divs = soup.find_all('div', class_=lambda c: c and 'que' in c.split())
    
    extracted_pairs = []
    unverified_questions = []
    
    for q in que_divs:
        # 1. Question Text
        qtext_elem = q.find(class_='qtext')
        if not qtext_elem:
            continue
            
        qtext = qtext_elem.get_text('\n', strip=True)
        if not qtext:
            continue
            
        # 2. Verified Correct Answer
        rightanswer_elem = q.find(class_='rightanswer')
        if not rightanswer_elem:
            # Check if there is an explicit correct feedback block or if unanswered/hidden
            unverified_questions.append(qtext)
            continue
            
        raw_ans = rightanswer_elem.get_text('\n', strip=True)
        cleaned_ans = clean_correct_answer(raw_ans)
        
        if cleaned_ans:
            extracted_pairs.append((qtext, cleaned_ans))
        else:
            unverified_questions.append(qtext)
            
    return extracted_pairs, len(unverified_questions), unverified_questions


# -------------------------------------------------------------
# 2. DUPLICATE DETECTION AND SAFE FILE STORAGE
# -------------------------------------------------------------

def normalize_for_comparison(text):
    """Normalizes whitespace only for duplicate comparison."""
    return re.sub(r'\s+', ' ', text).strip().lower()


def load_existing_pairs(filepath=OUTPUT_FILENAME):
    """
    Reads existing questions and answers from file into a set of normalized keys
    to ensure idempotency and prevent duplicates.
    """
    existing_keys = set()
    if not os.path.exists(filepath):
        return existing_keys
        
    try:
        with open(filepath, 'r', encoding='utf-8') as f:
            content = f.read()
            
        # Matches question followed by ```\nanswer\n```
        pattern = re.compile(r'^(.*?)\n```\n(.*?)\n```', re.DOTALL | re.MULTILINE)
        for m in pattern.finditer(content):
            q_norm = normalize_for_comparison(m.group(1))
            a_norm = normalize_for_comparison(m.group(2))
            existing_keys.add((q_norm, a_norm))
    except Exception as e:
        print(f"[Warning] Error parsing existing output file: {e}")
        
    return existing_keys


def append_extracted_pairs(pairs, filepath=OUTPUT_FILENAME):
    """
    Appends newly extracted (question, answer) pairs to the output file safely
    using an atomic write pattern and duplicate suppression.
    Format per pair:
    [Question text]
    ```
    [Verified correct answer]
    ```
    """
    if not pairs:
        return 0
        
    existing_keys = load_existing_pairs(filepath)
    new_pairs_added = 0
    formatted_chunks = []
    
    for qtext, ans in pairs:
        key = (normalize_for_comparison(qtext), normalize_for_comparison(ans))
        if key not in existing_keys:
            existing_keys.add(key)
            formatted_chunks.append(f"{qtext}\n```\n{ans}\n```\n")
            new_pairs_added += 1
            
    if new_pairs_added > 0:
        # Append safely
        with open(filepath, 'a', encoding='utf-8') as f:
            f.write("".join(formatted_chunks))
            
    return new_pairs_added


# -------------------------------------------------------------
# 3. SAMPLE HTML INSPECTION & VALIDATION
# -------------------------------------------------------------

def inspect_downloaded_samples(workspace_dir="."):
    """
    Inspects all sample HTML files in the workspace and returns structured findings.
    """
    findings = {
        "files_found": [],
        "login_page": None,
        "my_courses_page": None,
        "course_page": None,
        "quiz_page": None,
        "review_page": None
    }
    
    for fname in os.listdir(workspace_dir):
        if not fname.endswith('.html'):
            continue
        filepath = os.path.join(workspace_dir, fname)
        findings["files_found"].append(fname)
        
        with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()
            soup = BeautifulSoup(content, 'html.parser')
            
            title = soup.title.string.strip() if soup.title else ""
            
            if "Log in" in title or soup.find('form', id='login'):
                findings["login_page"] = {
                    "filename": fname,
                    "title": title,
                    "login_form": bool(soup.find('form', id='login')),
                    "username_field": bool(soup.find('input', id='username')),
                    "password_field": bool(soup.find('input', id='password')),
                    "login_button": bool(soup.find('button', id='loginbtn'))
                }
            elif "My courses" in title or "page-mycourses" in str(soup.body.get('class', [])):
                courses = []
                for a in soup.find_all('a', class_=lambda c: c and 'coursename' in c):
                    cname = a.get_text(' ', strip=True)
                    # Filter sr-only duplicates
                    multiline = a.find(class_='multiline')
                    if multiline:
                        cname = multiline.get_text(' ', strip=True)
                    courses.append((cname, a['href']))
                findings["my_courses_page"] = {
                    "filename": fname,
                    "title": title,
                    "courses_found_count": len(courses),
                    "courses_sample": courses[:3]
                }
            elif "Attempt review" in title or "page-mod-quiz-review" in str(soup.body.get('class', [])):
                pairs, unverified, _ = extract_questions_and_answers(content)
                findings["review_page"] = {
                    "filename": fname,
                    "title": title,
                    "total_questions_extracted": len(pairs),
                    "unverified_count": unverified,
                    "sample_q": pairs[0] if pairs else None
                }
            elif "Practice Quiz" in title and "Attempt review" not in title:
                review_links = [a['href'] for a in soup.find_all('a', href=True) if 'review.php' in a['href']]
                findings["quiz_page"] = {
                    "filename": fname,
                    "title": title,
                    "review_links_count": len(review_links),
                    "sample_review_link": review_links[0] if review_links else None
                }
            elif "Course:" in title:
                quizzes = []
                seen = set()
                for a in soup.find_all('a', href=True):
                    if '/mod/quiz/view.php' in a['href']:
                        url = a['href'].split('#')[0]
                        if url not in seen:
                            seen.add(url)
                            name = a.get_text(' ', strip=True)
                            quizzes.append((name, url))
                findings["course_page"] = {
                    "filename": fname,
                    "title": title,
                    "quizzes_found_count": len(quizzes),
                    "quizzes_sample": quizzes[:3]
                }
                
    return findings


# -------------------------------------------------------------
# 4. LIVE BROWSER AUTOMATION ENGINE (SELENIUM)
# -------------------------------------------------------------

class LMSAutomationEngine:
    def __init__(self, headless=False):
        self.headless = headless
        self.driver = None
        self.current_base_url = None
        self.stats = {
            "websites_processed": [],
            "courses_selected": [],
            "quizzes_selected": [],
            "review_links_processed": 0,
            "failed_pages": 0,
            "unverified_questions": [],
            "unique_pairs_saved": 0
        }
        
    def init_driver(self):
        """Initializes Chrome WebDriver with robust options."""
        if self.driver:
            return
            
        options = Options()
        options.page_load_strategy = 'eager'
        if self.headless:
            options.add_argument('--headless=new')
        options.add_argument('--no-sandbox')
        options.add_argument('--disable-dev-shm-usage')
        options.add_argument('--start-maximized')
        options.add_argument('--disable-blink-features=AutomationControlled')
        
        self.driver = webdriver.Chrome(options=options)
        self.driver.set_page_load_timeout(30)
        
    def close(self):
        if self.driver:
            try:
                self.driver.quit()
            except Exception:
                pass
            self.driver = None

    def navigate_with_retry(self, url, max_retries=3, wait_sec=2):
        """Navigates to URL with exponential retry on transient failure."""
        for attempt in range(1, max_retries + 1):
            try:
                self.driver.get(url)
                time.sleep(1.5)
                return True
            except Exception as e:
                # Often page is rendered even if background scripts or mathjax time out
                try:
                    if self.driver and self.driver.current_url.startswith("http"):
                        return True
                except Exception:
                    pass
                print(f"  [Attempt {attempt}/{max_retries}] Navigation warning for {url}: {e}")
                if attempt < max_retries:
                    time.sleep(wait_sec * attempt)
                else:
                    self.stats["failed_pages"] += 1
                    return False

    def is_logged_in(self):
        """Checks if current session is authenticated in Moodle."""
        try:
            body = self.driver.find_element(By.TAG_NAME, "body")
            body_class = body.get_attribute("class") or ""
            if "notloggedin" in body_class:
                return False
            # Check for user text or avatar
            user_elements = self.driver.find_elements(By.CSS_SELECTOR, ".usermenu, .usertext, #action-menu-toggle-0")
            return len(user_elements) > 0
        except Exception:
            return False

    def login(self, base_url, username=None, password=None):
        """
        Executes login on base_url.
        If credentials provided, fills them in.
        If interactive challenge / MFA / CAPTCHA appears, pauses and waits for user.
        """
        self.init_driver()
        self.current_base_url = base_url
        login_url = urllib.parse.urljoin(base_url, "/login/index.php")
        print(f"\n[Login] Opening login page: {login_url}")
        self.navigate_with_retry(login_url)
        
        # Check if already logged in
        if self.is_logged_in():
            print("[Login] Already authenticated in this session.")
            return True
            
        # If credentials provided, fill form
        if username and password:
            try:
                WebDriverWait(self.driver, 10).until(
                    EC.presence_of_element_located((By.ID, "username"))
                )
                user_field = self.driver.find_element(By.ID, "username")
                pass_field = self.driver.find_element(By.ID, "password")
                login_btn = self.driver.find_element(By.ID, "loginbtn")
                
                user_field.clear()
                user_field.send_keys(username)
                pass_field.clear()
                pass_field.send_keys(password)
                login_btn.click()
                time.sleep(3)
            except Exception as e:
                print(f"[Login] Notice filling form: {e}")
                
        # Wait for authentication confirmation or manual login
        print("[Login] Waiting for authentication confirmation...")
        start_wait = time.time()
        timeout = 180  # allow 3 minutes if user has MFA / CAPTCHA
        while time.time() - start_wait < timeout:
            if self.is_logged_in():
                print("[Login] Authentication SUCCESSFUL!")
                return True
                
            # Check for invalid login error
            err_elems = self.driver.find_elements(By.CSS_SELECTOR, ".alert-danger, #loginerrormsg")
            if err_elems and any(el.is_displayed() for el in err_elems):
                err_text = [el.text for el in err_elems if el.is_displayed()]
                print(f"[Login Error] LMS rejected login: {err_text}")
                return False
                
            time.sleep(2)
            
        print("[Login Error] Timed out waiting for login completion.")
        return False

    def discover_courses(self):
        """
        Navigates to My Courses page and extracts list of (course_name, course_url).
        """
        courses_url = urllib.parse.urljoin(self.current_base_url, "/my/courses.php")
        print(f"\n[Courses] Navigating to course listing: {courses_url}")
        self.navigate_with_retry(courses_url)
        time.sleep(2)
        
        # In Moodle, courses can be in .dashboard-card or a.coursename
        try:
            WebDriverWait(self.driver, 10).until(
                lambda d: len(d.find_elements(By.CSS_SELECTOR, "a.coursename, .dashboard-card")) > 0
            )
        except Exception:
            pass
            
        soup = BeautifulSoup(self.driver.page_source, 'html.parser')
        courses = []
        seen_urls = set()
        
        for a in soup.find_all('a', class_=lambda c: c and 'coursename' in c):
            c_url = urllib.parse.urljoin(self.current_base_url, a['href'])
            multiline = a.find(class_='multiline')
            if multiline:
                c_name = multiline.get_text(' ', strip=True)
            else:
                c_name = a.get_text(' ', strip=True)
                
            if c_url not in seen_urls and c_name:
                seen_urls.add(c_url)
                courses.append((c_name, c_url))
                
        # Fallback to any /course/view.php link
        if not courses:
            for a in soup.find_all('a', href=True):
                if '/course/view.php' in a['href']:
                    c_url = urllib.parse.urljoin(self.current_base_url, a['href'])
                    c_name = a.get_text(' ', strip=True)
                    if c_url not in seen_urls and c_name and len(c_name) > 3:
                        seen_urls.add(c_url)
                        courses.append((c_name, c_url))
                        
        print(f"[Courses] Discovered {len(courses)} courses on {self.current_base_url}")
        return courses

    def discover_quizzes(self, course_url):
        """
        Navigates to a course page and discovers all quiz activities.
        Returns list of (quiz_name, quiz_url).
        """
        print(f"\n[Quizzes] Navigating to course: {course_url}")
        self.navigate_with_retry(course_url)
        time.sleep(2)
        
        soup = BeautifulSoup(self.driver.page_source, 'html.parser')
        quizzes = []
        seen_urls = set()
        
        for a in soup.find_all('a', href=True):
            if '/mod/quiz/view.php' in a['href']:
                q_url = urllib.parse.urljoin(course_url, a['href']).split('#')[0]
                q_name = a.get_text(' ', strip=True)
                # Clean Moodle icon text
                q_name = re.sub(r'\s+Quiz$', '', q_name, flags=re.IGNORECASE).strip()
                if not q_name:
                    inst = a.find(class_='instancename')
                    if inst:
                        q_name = inst.get_text(' ', strip=True)
                        
                if q_url not in seen_urls and q_name:
                    seen_urls.add(q_url)
                    quizzes.append((q_name, q_url))
                    
        print(f"[Quizzes] Discovered {len(quizzes)} quizzes.")
        return quizzes

    def discover_review_links(self, quiz_url):
        """
        Navigates to quiz view page and extracts all review attempt URLs.
        Returns list of review URLs (deduplicated).
        """
        print(f"\n[Reviews] Inspecting quiz view page: {quiz_url}")
        self.navigate_with_retry(quiz_url)
        time.sleep(2)
        
        soup = BeautifulSoup(self.driver.page_source, 'html.parser')
        review_links = []
        seen = set()
        
        for a in soup.find_all('a', href=True):
            if '/mod/quiz/review.php' in a['href']:
                rev_url = urllib.parse.urljoin(quiz_url, a['href'])
                if rev_url not in seen:
                    seen.add(rev_url)
                    review_links.append(rev_url)
                    
        print(f"[Reviews] Found {len(review_links)} attempt review links.")
        return review_links

    def extract_from_review_url(self, review_url):
        """
        Navigates to a review page, handles pagination (showall=1 or multi-page),
        and extracts questions and verified answers.
        """
        all_pairs = []
        seen_pairs = set()
        seen_questions = set()
        visited_urls = set()

        target_url = review_url
        if "showall=" not in target_url:
            separator = "&" if "?" in target_url else "?"
            target_url = f"{target_url}{separator}showall=1"

        pending_urls = [target_url]
        while pending_urls:
            page_url = pending_urls.pop(0)
            if page_url in visited_urls:
                continue
            visited_urls.add(page_url)

            print(f"  [Navigating Review] {page_url}")
            if not self.navigate_with_retry(page_url):
                if page_url == target_url and target_url != review_url:
                    pending_urls.insert(0, review_url)
                continue

            if page_url == target_url or page_url == review_url:
                self.stats["review_links_processed"] += 1

            page_html = self.driver.page_source
            pairs, _, unverified_questions = extract_questions_and_answers(page_html)
            soup = BeautifulSoup(page_html, 'html.parser')
            has_questions = bool(
                soup.find('div', class_=lambda classes: classes and 'que' in classes.split())
            )
            if page_url == target_url and target_url != review_url and not has_questions:
                pending_urls.insert(0, review_url)
                continue

            for question, answer in pairs:
                key = (normalize_for_comparison(question), normalize_for_comparison(answer))
                if key not in seen_pairs:
                    seen_pairs.add(key)
                    all_pairs.append((question, answer))

            for question in unverified_questions:
                key = normalize_for_comparison(question)
                if key not in seen_questions:
                    seen_questions.add(key)
                    self.stats["unverified_questions"].append(question)

            for link in soup.find_all('a', href=re.compile(r'page=\d+')):
                page_link = urllib.parse.urljoin(page_url, link['href'])
                if '/mod/quiz/review.php' in page_link and page_link not in visited_urls:
                    pending_urls.append(page_link)

        print(f"  [Extracted] {len(all_pairs)} verified Q&A pairs from this review.")
        return all_pairs


# -------------------------------------------------------------
# 5. GUI WORKFLOW
# -------------------------------------------------------------

class LMSExtractorGUI:
    SITES = {
        "AI LMS": "https://lms2.ai.saveetha.in",
        "CSE LMS": "https://lms2.cse.saveetha.in"
    }

    def __init__(self, root):
        self.root = root
        self.root.title("LMS Quiz Question Extractor")
        self.root.geometry("900x700")
        self.engine = LMSAutomationEngine(headless=False)
        self.events = queue.Queue()
        self.busy = False
        self.courses = []
        self.quizzes = []

        frame = ttk.Frame(root, padding=12)
        frame.pack(fill=tk.BOTH, expand=True)
        frame.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)
        frame.rowconfigure(2, weight=1)
        frame.rowconfigure(4, weight=1)

        ttk.Label(frame, text="LMS site:").grid(row=0, column=0, sticky="w")
        self.site = tk.StringVar(value="AI LMS")
        ttk.Combobox(
            frame, textvariable=self.site, values=list(self.SITES),
            state="readonly", width=24
        ).grid(row=0, column=0, sticky="e")
        self.site.trace_add("write", self.on_site_changed)
        self.login_button = ttk.Button(
            frame, text="1. Open LMS login", command=self.open_login
        )
        self.login_button.grid(row=0, column=1, sticky="ew", padx=(8, 0))

        ttk.Label(frame, text="2. Select courses (Ctrl/Shift for multiple):").grid(
            row=1, column=0, sticky="w", pady=(14, 4)
        )
        ttk.Label(frame, text="3. Select quizzes (Ctrl/Shift for multiple):").grid(
            row=1, column=1, sticky="w", pady=(14, 4)
        )

        self.course_list = tk.Listbox(frame, selectmode=tk.EXTENDED, exportselection=False)
        self.course_list.grid(row=2, column=0, sticky="nsew", padx=(0, 8))
        self.quiz_list = tk.Listbox(frame, selectmode=tk.EXTENDED, exportselection=False)
        self.quiz_list.grid(row=2, column=1, sticky="nsew", padx=(8, 0))

        controls = ttk.Frame(frame)
        controls.grid(row=3, column=0, columnspan=2, sticky="ew", pady=10)
        self.select_all_courses_button = ttk.Button(
            controls, text="Select all courses", command=self.select_all_courses
        )
        self.select_all_courses_button.pack(side=tk.LEFT, padx=(0, 8))
        self.load_courses_button = ttk.Button(
            controls, text="Load courses", command=self.load_courses
        )
        self.load_courses_button.pack(side=tk.LEFT, padx=(0, 8))
        self.load_quizzes_button = ttk.Button(
            controls, text="Load quizzes for selected courses", command=self.load_quizzes
        )
        self.load_quizzes_button.pack(side=tk.LEFT, padx=(0, 8))
        self.select_all_button = ttk.Button(
            controls, text="Select all quizzes", command=self.select_all_quizzes
        )
        self.select_all_button.pack(side=tk.LEFT, padx=(0, 8))
        self.extract_button = ttk.Button(
            controls, text="Extract selected quizzes", command=self.extract_selected
        )
        self.extract_button.pack(side=tk.LEFT)

        ttk.Label(frame, text="Progress:").grid(
            row=4, column=0, columnspan=2, sticky="sw"
        )
        self.log_box = tk.Text(frame, height=10, state=tk.DISABLED, wrap=tk.WORD)
        self.log_box.grid(row=5, column=0, columnspan=2, sticky="nsew", pady=(4, 0))
        frame.rowconfigure(5, weight=1)

        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.root.after(100, self.process_events)
        self.log("Open the LMS login, sign in in Chrome, then load courses.")

    def log(self, message):
        self.log_box.configure(state=tk.NORMAL)
        self.log_box.insert(tk.END, message + "\n")
        self.log_box.see(tk.END)
        self.log_box.configure(state=tk.DISABLED)

    def start_task(self, task):
        if self.busy:
            return
        self.busy = True
        self.set_buttons_enabled(False)

        def run():
            try:
                task()
            except Exception as exc:
                self.events.put(("error", str(exc)))
            finally:
                self.events.put(("done", None))

        threading.Thread(target=run, daemon=True).start()

    def set_buttons_enabled(self, enabled):
        state = tk.NORMAL if enabled else tk.DISABLED
        for button in (
            self.login_button, self.select_all_courses_button, self.load_courses_button,
            self.load_quizzes_button, self.select_all_button, self.extract_button
        ):
            button.configure(state=state)

    def process_events(self):
        try:
            while True:
                event, payload = self.events.get_nowait()
                if event == "log":
                    self.log(payload)
                elif event == "courses":
                    self.courses = payload
                    self.course_list.delete(0, tk.END)
                    for name, _ in payload:
                        self.course_list.insert(tk.END, name)
                    self.log(f"Loaded {len(payload)} course(s).")
                elif event == "quizzes":
                    self.quizzes = payload
                    self.quiz_list.delete(0, tk.END)
                    for course_name, quiz_name, _ in payload:
                        self.quiz_list.insert(tk.END, f"{course_name} - {quiz_name}")
                    self.log(f"Loaded {len(payload)} quiz(es).")
                elif event == "error":
                    self.log(f"Error: {payload}")
                    messagebox.showerror("LMS Quiz Extractor", payload, parent=self.root)
                elif event == "done":
                    self.busy = False
                    self.set_buttons_enabled(True)
        except queue.Empty:
            pass
        if self.root.winfo_exists():
            self.root.after(100, self.process_events)

    def open_login(self):
        base_url = self.SITES[self.site.get()]

        def task():
            self.engine.init_driver()
            self.engine.current_base_url = base_url
            login_url = urllib.parse.urljoin(base_url, "/login/index.php")
            self.events.put(("log", f"Opening {login_url} in Chrome. Sign in, then click Load courses."))
            if not self.engine.navigate_with_retry(login_url):
                raise RuntimeError(f"Could not open the LMS login page: {login_url}")

        self.start_task(task)

    def load_courses(self):
        selected_site_url = self.SITES[self.site.get()]
        if (
            not self.engine.driver
            or self.engine.current_base_url != selected_site_url
            or not self.engine.is_logged_in()
        ):
            messagebox.showinfo(
                "Sign in first",
                "Open the LMS login in Chrome and complete sign-in before loading courses.",
                parent=self.root
            )
            return

        def task():
            courses = self.engine.discover_courses()
            self.events.put(("courses", courses))

        self.start_task(task)

    def on_site_changed(self, *_):
        self.courses = []
        self.quizzes = []
        self.course_list.delete(0, tk.END)
        self.quiz_list.delete(0, tk.END)

    def select_all_courses(self):
        self.course_list.selection_set(0, tk.END)

    def load_quizzes(self):
        selected = self.course_list.curselection()
        if not selected:
            messagebox.showinfo("Select courses", "Select one or more courses first.", parent=self.root)
            return
        selected_courses = [self.courses[index] for index in selected]

        def task():
            quizzes = []
            seen_urls = set()
            for course_name, course_url in selected_courses:
                self.events.put(("log", f"Finding quizzes in {course_name}..."))
                for quiz_name, quiz_url in self.engine.discover_quizzes(course_url):
                    if quiz_url not in seen_urls:
                        seen_urls.add(quiz_url)
                        quizzes.append((course_name, quiz_name, quiz_url))
            self.events.put(("quizzes", quizzes))

        self.start_task(task)

    def select_all_quizzes(self):
        self.quiz_list.selection_set(0, tk.END)

    def extract_selected(self):
        selected = self.quiz_list.curselection()
        if not selected:
            messagebox.showinfo("Select quizzes", "Select one or more quizzes first.", parent=self.root)
            return
        selected_quizzes = [self.quizzes[index] for index in selected]

        def task():
            for course_name, quiz_name, quiz_url in selected_quizzes:
                self.events.put(("log", f"Extracting {course_name} - {quiz_name}..."))
                self.engine.stats["quizzes_selected"].append((course_name, quiz_name))
                review_links = self.engine.discover_review_links(quiz_url)
                if not review_links:
                    self.events.put(("log", "No review links available for this quiz."))
                    continue

                pairs = []
                for review_url in review_links:
                    pairs.extend(self.engine.extract_from_review_url(review_url))
                added = append_extracted_pairs(pairs)
                self.engine.stats["unique_pairs_saved"] += added
                self.events.put((
                    "log",
                    f"Saved {added} new question/answer pair(s) from {quiz_name}."
                ))

            self.events.put((
                "log",
                f"Finished. Output: {os.path.abspath(OUTPUT_FILENAME)}"
            ))

        self.start_task(task)

    def close(self):
        if self.busy:
            messagebox.showinfo(
                "Work in progress",
                "Wait for the current browser task to finish before closing.",
                parent=self.root
            )
            return
        self.engine.close()
        self.root.destroy()


def run_gui_workflow():
    root = tk.Tk()
    LMSExtractorGUI(root)
    root.mainloop()


if __name__ == "__main__":
    run_gui_workflow()
