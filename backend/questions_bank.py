"""
Offline question bank for assessments, and starter-code helpers.

This is the only built-in bank. Assessments use it when AI generation is not
configured, when a candidate has no skills to tailor questions to, and to fill
in anything generation fails to produce. Each assessment samples its own
questions from it, across as many categories as possible, and every
assessment's option order is shuffled with the answer key moved to match
(``shuffle_mcq_options`` and ``shuffle_scenario_options``), so candidates
cannot share an answer pattern.

Randomness comes from the operating system and is never seeded, so nobody can
work out which questions or which option order another candidate received.
"""

import copy
import random
import re

from mcq_answers import resolve_correct_index


_LANGUAGE_ALIASES = {
    "python": "python",
    "python3": "python",
    "py": "python",
    "javascript": "javascript",
    "js": "javascript",
    "node": "javascript",
    "node.js": "javascript",
    "nodejs": "javascript",
}


def get_starter_function_name(starter_code, language):
    """Return the callable name only for code the preview harness understands."""
    if not isinstance(starter_code, str):
        return None
    if language == "python":
        match = re.search(r"^def\s+(\w+)\s*\(", starter_code, re.MULTILINE)
    elif language == "javascript":
        match = re.search(r"function\s+(\w+)\s*\(", starter_code)
    else:
        return None
    return match.group(1) if match else None


def normalize_starter_code(starter_code):
    """Canonicalize provider output to runnable language/source pairs."""
    if not isinstance(starter_code, dict):
        return {}

    normalized = {}
    for raw_language, raw_source in starter_code.items():
        language = _LANGUAGE_ALIASES.get(str(raw_language).strip().casefold())
        source = raw_source.strip() if isinstance(raw_source, str) else ""
        if language and source and get_starter_function_name(source, language):
            normalized.setdefault(language, source)

    legacy_signature = starter_code.get("function_signature")
    if "python" not in normalized and isinstance(legacy_signature, str):
        signature = legacy_signature.strip()
        if re.fullmatch(r"def\s+\w+\s*\([^\n]*\)\s*(?:->\s*[^:]+)?\s*:", signature):
            source = f"from __future__ import annotations\n\n{signature}\n    pass"
            normalized["python"] = source

    return normalized


# ============================================================================
#                              RANDOM SAMPLING
# ============================================================================

_RANDOM = random.SystemRandom()


def _random(rng):
    return _RANDOM if rng is None else rng


def shuffled(items, *, rng=None):
    """Return a new list holding ``items`` in random order."""
    items = list(items)
    _random(rng).shuffle(items)
    return items


def _spread_sample(pool, count, rng, *, group_key, exclude=()):
    """Pick up to ``count`` items, taking one per group before repeating any group."""
    excluded = {text.casefold() for text in exclude}
    groups = {}
    for item in pool:
        if item["text_key"].casefold() not in excluded:
            groups.setdefault(item[group_key], []).append(item)
    buckets = list(groups.values())
    for bucket in buckets:
        rng.shuffle(bucket)
    rng.shuffle(buckets)
    picked = []
    while len(picked) < count and any(buckets):
        for bucket in buckets:
            if bucket and len(picked) < count:
                picked.append(bucket.pop())
    rng.shuffle(picked)
    return picked


# ============================================================================
#                          MULTIPLE-CHOICE QUESTIONS
# ============================================================================

def _mcq(question, options, answer, category, difficulty="easy"):
    if answer not in options or len(options) != 4 or len(set(options)) != 4:
        raise ValueError(f"invalid bank question: {question}")
    return {
        "question": question,
        "options": options,
        "correct_answer": answer,
        "category": category,
        "difficulty": difficulty,
        "time_limit": 60,
    }


TECHNICAL_MCQS = [
    # Algorithms
    _mcq("What is the time complexity of binary search on a sorted array of n elements?",
         ["O(n)", "O(log n)", "O(n log n)", "O(1)"], "O(log n)", "algorithms"),
    _mcq("Which of these sorting algorithms has the best average-case time complexity?",
         ["Bubble sort", "Insertion sort", "Merge sort", "Selection sort"],
         "Merge sort", "algorithms"),
    _mcq("What is the worst-case time complexity of quicksort when the pivot is always "
         "the first element?",
         ["O(n log n)", "O(n²)", "O(n)", "O(log n)"], "O(n²)", "algorithms", "medium"),
    _mcq("Which algorithm finds the shortest paths from one node in a graph whose edge "
         "weights are all non-negative?",
         ["Dijkstra's algorithm", "Kruskal's algorithm", "Depth-first search",
          "Topological sort"],
         "Dijkstra's algorithm", "algorithms", "medium"),
    _mcq("On an unweighted graph, breadth-first search from a node finds…",
         ["The shortest path to every reachable node, counted in edges",
          "A minimum spanning tree", "A topological order of the nodes",
          "The longest path to every node"],
         "The shortest path to every reachable node, counted in edges",
         "algorithms", "medium"),
    _mcq("What does memoization do?",
         ["Caches the results of function calls so they are not computed again",
          "Frees memory that is no longer used", "Writes program state to disk",
          "Compresses data held in memory"],
         "Caches the results of function calls so they are not computed again",
         "algorithms"),
    # Data structures
    _mcq("Which data structure works on a Last In, First Out (LIFO) basis?",
         ["Queue", "Stack", "Linked list", "Binary tree"], "Stack", "data-structures"),
    _mcq("Which data structure works on a First In, First Out (FIFO) basis?",
         ["Stack", "Queue", "Binary search tree", "Hash set"], "Queue", "data-structures"),
    _mcq("What is the average time complexity of looking up a key in a hash table?",
         ["O(1)", "O(log n)", "O(n)", "O(n log n)"], "O(1)", "data-structures"),
    _mcq("In what order does an in-order traversal of a binary search tree visit the keys?",
         ["Ascending order", "Descending order", "The order they were inserted",
          "Level by level from the root"],
         "Ascending order", "data-structures", "medium"),
    _mcq("Which data structure is usually used to implement a priority queue?",
         ["Heap", "Stack", "Linked list", "Hash table"], "Heap", "data-structures", "medium"),
    # Python
    _mcq("In Python, what does len([1, [2, 3], 4]) return?",
         ["3", "4", "5", "It raises an error"], "3", "python"),
    _mcq("Which of these built-in Python types is immutable?",
         ["list", "dict", "set", "tuple"], "tuple", "python"),
    _mcq("Which keyword makes a Python function a generator?",
         ["yield", "return", "await", "lambda"], "yield", "python"),
    _mcq("In Python 3, what is the type of the result of 3 / 2?",
         ["int", "float", "str", "complex"], "float", "python"),
    _mcq("What happens with a mutable default argument, as in def add(item, items=[])?",
         ["Every call that uses the default shares the same list",
          "A new empty list is created on every call",
          "Python raises a SyntaxError",
          "The list is copied before each call"],
         "Every call that uses the default shares the same list", "python", "medium"),
    # JavaScript
    _mcq("What is the difference between == and === in JavaScript?",
         ["=== compares value and type; == converts types before comparing",
          "== compares value and type; === converts types before comparing",
          "There is no difference",
          "=== can only compare numbers"],
         "=== compares value and type; == converts types before comparing", "javascript"),
    _mcq("What does typeof null return in JavaScript?",
         ['"null"', '"object"', '"undefined"', '"number"'], '"object"', "javascript", "medium"),
    _mcq("Which JavaScript keyword declares a block-scoped variable that cannot be reassigned?",
         ["const", "var", "let", "static"], "const", "javascript"),
    _mcq("What is a closure in JavaScript?",
         ["A function together with the variables of the scope it was created in",
          "A function that stops the program",
          "A method that closes a network connection",
          "A loop that runs a fixed number of times"],
         "A function together with the variables of the scope it was created in",
         "javascript", "medium"),
    _mcq("What does Promise.all do when one of the promises it is given rejects?",
         ["It rejects with that promise's reason",
          "It resolves with the results of the other promises",
          "It ignores the rejection and keeps waiting",
          "It retries the rejected promise"],
         "It rejects with that promise's reason", "javascript", "medium"),
    # Databases
    _mcq("Which SQL clause filters groups after aggregation?",
         ["HAVING", "WHERE", "ORDER BY", "LIMIT"], "HAVING", "databases", "medium"),
    _mcq("What does an INNER JOIN return?",
         ["Only rows that have matching values in both tables",
          "Every row from the left table",
          "Every row from both tables",
          "Only rows that have no match"],
         "Only rows that have matching values in both tables", "databases"),
    _mcq("What is the main purpose of a database index?",
         ["To speed up finding rows", "To back up the data",
          "To encrypt the data", "To normalize the tables"],
         "To speed up finding rows", "databases"),
    _mcq("Which ACID property guarantees that a committed transaction survives a crash?",
         ["Durability", "Atomicity", "Consistency", "Isolation"],
         "Durability", "databases", "medium"),
    _mcq("Which SQL statement removes only the rows that match a condition?",
         ["DELETE", "DROP", "TRUNCATE", "ALTER"], "DELETE", "databases"),
    _mcq("Which statement about a primary key is true?",
         ["It uniquely identifies each row and cannot be NULL",
          "It may contain duplicate values",
          "It must be a text column",
          "It always refers to another table"],
         "It uniquely identifies each row and cannot be NULL", "databases"),
    # Web
    _mcq("Which of these HTTP methods is idempotent?",
         ["POST", "PUT", "PATCH", "CONNECT"], "PUT", "web", "medium"),
    _mcq("Which HTTP status code means the requested resource was not found?",
         ["404", "200", "301", "500"], "404", "web"),
    _mcq("What does REST stand for?",
         ["Representational State Transfer", "Remote Execution Service Transfer",
          "Resource Execution State Transfer", "Remote State Transfer"],
         "Representational State Transfer", "web"),
    _mcq("Which status code should an API return when a request has no valid credentials?",
         ["401", "403", "404", "409"], "401", "web", "medium"),
    _mcq("What does CORS control?",
         ["Which other origins a browser lets read a server's responses",
          "How quickly a server responds",
          "Which ports a server listens on",
          "How cookies are encrypted"],
         "Which other origins a browser lets read a server's responses", "web", "medium"),
    # Version control
    _mcq("Which git command undoes an earlier commit by adding a new commit, without "
         "rewriting history?",
         ["git revert", "git reset --hard", "git rebase", "git stash"],
         "git revert", "version-control", "medium"),
    _mcq("What does git pull do?",
         ["Fetches changes from a remote and merges them into the current branch",
          "Uploads local commits to a remote",
          "Creates a new branch",
          "Deletes a remote branch"],
         "Fetches changes from a remote and merges them into the current branch",
         "version-control"),
    # Operating systems
    _mcq("What is a deadlock?",
         ["Tasks each waiting for a resource another holds, so none can continue",
          "A task that uses all of the CPU",
          "A crash caused by running out of memory",
          "A thread that finishes earlier than expected"],
         "Tasks each waiting for a resource another holds, so none can continue",
         "operating-systems", "medium"),
    _mcq("What is the main difference between a process and a thread?",
         ["Threads of one process share its memory; processes have separate memory",
          "Processes share memory; threads do not",
          "Threads can only run on one CPU core",
          "There is no difference"],
         "Threads of one process share its memory; processes have separate memory",
         "operating-systems", "medium"),
    # Networking
    _mcq("Which protocol translates a domain name such as example.com into an IP address?",
         ["DNS", "DHCP", "FTP", "SMTP"], "DNS", "networking"),
    _mcq("Which transport protocol guarantees reliable, in-order delivery?",
         ["TCP", "UDP", "IP", "ICMP"], "TCP", "networking"),
    # Security
    _mcq("Which practice prevents SQL injection?",
         ["Using parameterized queries", "Hiding database error messages",
          "Serving the site over HTTPS", "Changing the database password often"],
         "Using parameterized queries", "security"),
    _mcq("How should an application store user passwords?",
         ["As salted hashes from a slow algorithm such as bcrypt or Argon2",
          "As plain text in a protected table",
          "Encrypted with a key kept in the same database",
          "Base64-encoded"],
         "As salted hashes from a slow algorithm such as bcrypt or Argon2",
         "security", "medium"),
    _mcq("What does HTTPS add to HTTP?",
         ["Encryption and server authentication through TLS",
          "Faster page loads through compression",
          "Automatic caching of pages",
          "A separate port for APIs"],
         "Encryption and server authentication through TLS", "security"),
    # Software design and testing
    _mcq("What is the purpose of a unit test?",
         ["To check one small piece of code in isolation",
          "To test the whole system from end to end",
          "To measure performance under heavy load",
          "To check the user interface by hand"],
         "To check one small piece of code in isolation", "software-design"),
    _mcq("Which of these is NOT one of the SOLID principles?",
         ["Single responsibility", "Open/closed", "Liskov substitution",
          "Data encapsulation"],
         "Data encapsulation", "software-design", "medium"),
    _mcq("What does the DRY principle stand for?",
         ["Don't Repeat Yourself", "Do Repeat Yourself", "Data Ready Yet",
          "Design, Run, Yield"],
         "Don't Repeat Yourself", "software-design"),
    _mcq("In object-oriented programming, what is polymorphism?",
         ["Objects of different classes can be used through the same interface",
          "A class can hide its internal data",
          "A class can inherit from only one parent",
          "Objects are copied whenever they are passed to a function"],
         "Objects of different classes can be used through the same interface",
         "software-design", "medium"),
]

# Knowledge check for non-technical roles (sales, operations, design, HR, ...).
GENERAL_MCQS = [
    # Numeracy
    _mcq("A project has 12 tasks and is 25% complete. How many tasks remain?",
         ["3", "6", "9", "12"], "9", "numeracy"),
    _mcq("Three colleagues split 45 applications equally. How many does each review?",
         ["12", "15", "18", "20"], "15", "numeracy"),
    _mcq("A price rises from 200 to 250. What is the percentage increase?",
         ["20%", "25%", "30%", "50%"], "25%", "numeracy"),
    _mcq("Revenue is 80,000 and costs are 60,000. What is the profit margin?",
         ["20%", "25%", "33%", "75%"], "25%", "numeracy", "medium"),
    _mcq("An item costs ₹1,200 after a 20% discount. What was the original price?",
         ["₹1,440", "₹1,500", "₹1,000", "₹960"], "₹1,500", "numeracy", "medium"),
    _mcq("What is 15% of 840?", ["112", "126", "136", "142"], "126", "numeracy"),
    _mcq("A car travels 180 km in 3 hours. What is its average speed?",
         ["50 km/h", "60 km/h", "65 km/h", "90 km/h"], "60 km/h", "numeracy"),
    _mcq("The ratio of interns to staff is 2:5, and there are 35 staff. How many interns "
         "are there?",
         ["10", "12", "14", "15"], "14", "numeracy"),
    _mcq("₹10,000 earns 8% simple interest a year. How much interest does it earn in "
         "3 years?",
         ["₹800", "₹2,400", "₹2,597", "₹3,000"], "₹2,400", "numeracy", "medium"),
    _mcq("A task takes 45 minutes. How long do six of these tasks take?",
         ["3 hours", "4 hours", "4 hours 30 minutes", "5 hours"],
         "4 hours 30 minutes", "numeracy"),
    # Reasoning
    _mcq("Complete the series: 2, 6, 18, 54, ?", ["72", "108", "162", "216"], "162",
         "reasoning"),
    _mcq("Which number comes next: 3, 7, 15, 31, ?", ["47", "55", "62", "63"], "63",
         "reasoning", "medium"),
    _mcq("Which number comes next: 1, 4, 9, 16, 25, ?", ["30", "34", "36", "49"], "36",
         "reasoning"),
    _mcq("All managers are employees. Some employees work remotely. What must be true?",
         ["Some managers work remotely", "Every manager is an employee",
          "All remote workers are managers", "No manager works remotely"],
         "Every manager is an employee", "reasoning", "medium"),
    _mcq("Every report is reviewed before it is sent. This file is a report that was sent. "
         "What follows?",
         ["It was reviewed", "It was not reviewed", "Every reviewed file is a report",
          "Nothing can be concluded"],
         "It was reviewed", "reasoning"),
    _mcq("Priya is taller than Arun, and Arun is taller than Meera. Who is the shortest?",
         ["Meera", "Arun", "Priya", "It cannot be determined"], "Meera", "reasoning"),
    _mcq("If 5 people finish a job in 8 days, how long do 10 people take at the same rate?",
         ["2 days", "4 days", "8 days", "16 days"], "4 days", "reasoning"),
    _mcq("Today is Wednesday. What day will it be 10 days from now?",
         ["Friday", "Saturday", "Sunday", "Monday"], "Saturday", "reasoning"),
    _mcq("A clock shows 3:00. What is the angle between the hour and minute hands?",
         ["45°", "60°", "90°", "120°"], "90°", "reasoning"),
    _mcq("Which word does not belong with the others?",
         ["Invoice", "Receipt", "Quotation", "Holiday"], "Holiday", "reasoning"),
    # Communication
    _mcq("Which word is closest in meaning to 'concise'?",
         ["Brief", "Detailed", "Vague", "Formal"], "Brief", "communication"),
    _mcq("Which word is closest in meaning to 'mitigate'?",
         ["Reduce", "Ignore", "Increase", "Announce"], "Reduce", "communication", "medium"),
    _mcq("Which word is the opposite of 'expand'?",
         ["Contract", "Extend", "Enlarge", "Develop"], "Contract", "communication"),
    _mcq("Which sentence is grammatically correct?",
         ["Each of the employees has submitted a report.",
          "Each of the employees have submitted a report.",
          "Each of the employees are submitting a report.",
          "Each of the employees have submit a report."],
         "Each of the employees has submitted a report.", "communication", "medium"),
    _mcq("Which is the best subject line for an email asking a client to confirm a meeting?",
         ["Please confirm: project review on Friday at 3 PM", "Hello", "Meeting",
          "URGENT!!!"],
         "Please confirm: project review on Friday at 3 PM", "communication"),
    _mcq("Which greeting suits a first email to a client you have not met?",
         ["Dear Ms. Sharma", "Hey there", "Yo, Sharma", "Hi buddy"],
         "Dear Ms. Sharma", "communication"),
    _mcq("What does CC mean in an email?",
         ["Carbon copy", "Copy check", "Closed conversation", "Client contact"],
         "Carbon copy", "communication"),
    # Planning
    _mcq("Which of these is a SMART goal?",
         ["Improve sales", "Increase qualified leads by 10% by 31 March",
          "Work harder on outreach", "Become the best team"],
         "Increase qualified leads by 10% by 31 March", "planning"),
    _mcq("A meeting starts at 10:45 and lasts 95 minutes. When does it end?",
         ["11:55", "12:10", "12:20", "12:30"], "12:20", "planning"),
    _mcq("Which document records the agreed outcomes of a meeting?",
         ["Minutes", "Agenda", "Invitation", "Calendar"], "Minutes", "planning"),
    _mcq("A client report is due today, an internal survey tomorrow and a team-lunch plan "
         "next week. Which should you finish first?",
         ["The client report", "The internal survey", "The team-lunch plan",
          "Whichever is quickest"],
         "The client report", "planning"),
    _mcq("In the Eisenhower matrix, which tasks should you do first?",
         ["Urgent and important", "Important but not urgent",
          "Urgent but not important", "Neither urgent nor important"],
         "Urgent and important", "planning", "medium"),
    # Business
    _mcq("What is a key performance indicator (KPI)?",
         ["A measurable value that shows progress toward a goal",
          "A list of the day's tasks", "A company's mission statement",
          "A type of employment contract"],
         "A measurable value that shows progress toward a goal", "business"),
    _mcq("What does B2B mean?",
         ["Business to business", "Back to basics", "Business to buyer", "Brand to brand"],
         "Business to business", "business"),
    _mcq("What does GST stand for in India?",
         ["Goods and Services Tax", "General Sales Tax", "Government Service Tax",
          "Gross Sales Total"],
         "Goods and Services Tax", "business"),
    _mcq("Which of these is personal data that must be protected?",
         ["A customer's phone number", "The company's registered office address",
          "A published press release", "The office opening hours"],
         "A customer's phone number", "business", "medium"),
    _mcq("A customer is upset about a late delivery. What should you do first?",
         ["Listen, acknowledge the problem and apologise for the inconvenience",
          "Explain that delays are common", "Transfer the call straight away",
          "Offer a refund before hearing the details"],
         "Listen, acknowledge the problem and apologise for the inconvenience", "business"),
    # Data
    _mcq("In a bar chart of monthly sales, what does the tallest bar show?",
         ["The month with the highest sales", "The most recent month",
          "The month closest to the average", "The month with the most customers"],
         "The month with the highest sales", "data"),
    _mcq("Marketing is 25% of a ₹8,00,000 budget. How much is the marketing budget?",
         ["₹1,50,000", "₹2,00,000", "₹2,50,000", "₹3,20,000"], "₹2,00,000", "data"),
    _mcq("Sales fell from 500 units in May to 400 units in June. What was the percentage "
         "decrease?",
         ["10%", "20%", "25%", "80%"], "20%", "data", "medium"),
    _mcq("What is the median of 7, 3, 9, 1 and 5?", ["3", "5", "7", "25"], "5", "data"),
    _mcq("Monthly sales were 40, 55 and 70 units. What was the average?",
         ["50", "55", "60", "65"], "55", "data"),
    _mcq("Which tool suits tracking a budget with formulas best?",
         ["A spreadsheet", "A word processor", "Presentation software", "An email client"],
         "A spreadsheet", "data"),
]


def sample_mcqs(count, *, technical, rng=None, exclude=()):
    """Return up to ``count`` bank questions, numbered from 1, across categories.

    ``exclude`` holds question texts already in the assessment.
    """
    pool = TECHNICAL_MCQS if technical else GENERAL_MCQS
    picked = _spread_sample(
        [{**question, "text_key": question["question"]} for question in pool],
        count,
        _random(rng),
        group_key="category",
        exclude=exclude,
    )
    questions = []
    for index, question in enumerate(picked, start=1):
        question = copy.deepcopy(question)
        del question["text_key"]
        question["id"] = index
        question["correct_index"] = question["options"].index(question["correct_answer"])
        questions.append(question)
    return questions


# ============================================================================
#                          PSYCHOMETRIC SCENARIOS
# ============================================================================

def _scenario(trait, scenario, options, optimal_choice):
    if len(options) != 4 or len(set(options)) != 4 or not 0 <= optimal_choice <= 3:
        raise ValueError(f"invalid bank scenario: {scenario}")
    return {
        "scenario": scenario,
        "options": options,
        "trait": trait,
        "optimal_choice": optimal_choice,
    }


# Workplace situations that fit any role. The best response sits in a
# different position from scenario to scenario, and every assessment shuffles
# the options again.
PSYCHOMETRIC_SCENARIOS = [
    _scenario(
        "teamwork",
        "A teammate misses a deadline that your own work depends on. How do you respond?",
        [
            "Raise it with your manager straight away so the plan can be changed",
            "Talk to them privately, find out what happened and agree how to catch up",
            "Quietly take over their part so the deadline is not missed again",
            "Move your own deadline back and let the delay show in the results",
        ],
        1,
    ),
    _scenario(
        "integrity",
        "You find a mistake in a report you already sent to a client. Nobody else has "
        "noticed it. What do you do?",
        [
            "Leave it, because nobody has noticed and it may not matter",
            "Correct it quietly in the next report without mentioning it",
            "Tell your manager, correct the report and send the client the fixed version",
            "Wait and see whether the client raises it before doing anything",
        ],
        2,
    ),
    _scenario(
        "communication",
        "You disagree with a decision a senior colleague has made. How do you handle it?",
        [
            "Share your concerns with them privately, with facts and an alternative",
            "Go along with it, since they are more senior and know best",
            "Raise it with other colleagues first to see whether they agree",
            "Follow the decision on paper but do the work your own way",
        ],
        0,
    ),
    _scenario(
        "adaptability",
        "You are asked to do a task with a tool you have never used. What is your approach?",
        [
            "Tell your manager it is outside your skills and ask for another task",
            "Hand the task to a colleague who already knows the tool",
            "Say nothing and work it out alone, however long it takes",
            "Learn the basics, make a start and ask for help when you get stuck",
        ],
        3,
    ),
    _scenario(
        "leadership",
        "A colleague repeats a mistake you pointed out to them last week. How do you respond?",
        [
            "Point it out firmly so that they remember it this time",
            "Explain the issue again calmly and offer to go through it together",
            "Fix it yourself so the work is right and move on",
            "Let your manager know so that it goes on record",
        ],
        1,
    ),
    _scenario(
        "customer_focus",
        "A client asks for something your company does not offer. What do you do?",
        [
            "Agree to it anyway and work out the details later",
            "Tell them it is not possible and move on to the next topic",
            "Explain what you can offer instead and help them find a good option",
            "Say you will look into it and wait to see whether they ask again",
        ],
        2,
    ),
    _scenario(
        "time_management",
        "Two managers each give you an urgent task due at the same time. What do you do?",
        [
            "Tell both managers about the clash and agree the priorities with them",
            "Do the task for the more senior manager first",
            "Work late on both and say nothing about the clash",
            "Start with whichever task is quicker to finish",
        ],
        0,
    ),
    _scenario(
        "accountability",
        "You realise you will miss a deadline you committed to. When do you tell the people "
        "who depend on it?",
        [
            "Only if they ask how the work is going",
            "Just after the deadline passes, with an apology",
            "When the work is finished, so you can give a firm date",
            "As soon as you know, with a realistic new date and your plan",
        ],
        3,
    ),
    _scenario(
        "conflict_resolution",
        "Two teammates are arguing in a meeting and it is holding up the discussion. "
        "What do you do?",
        [
            "Stay out of it and wait for them to finish",
            "Suggest noting both views and agreeing how to decide, then move on",
            "Support the person whose view you agree with",
            "Ask the most senior person present to settle it",
        ],
        1,
    ),
    _scenario(
        "learning",
        "Your manager gives you critical feedback on a piece of work. How do you respond?",
        [
            "Explain the reasons for your choices so they see your side",
            "Accept it without comment and carry on as before",
            "Ask questions to understand it and agree what to change next time",
            "Check with a colleague whether the feedback is fair",
        ],
        2,
    ),
    _scenario(
        "resilience",
        "You have an unusually heavy week with several deadlines. How do you cope?",
        [
            "List the tasks, plan the week by priority and flag early what may slip",
            "Deal with each request as it arrives so nothing waits",
            "Skip breaks and work late every day until the week is over",
            "Quietly let the least important deadlines pass",
        ],
        0,
    ),
    _scenario(
        "collaboration",
        "A colleague from another team asks for help while you are busy. What do you do?",
        [
            "Tell them you are too busy this week",
            "Stop your own work straight away to help them",
            "Agree to help and fit it in if you find time",
            "Explain you are busy now and offer a specific time when you can help",
        ],
        3,
    ),
    _scenario(
        "integrity",
        "A friend outside the company asks about a project that has not been announced. "
        "What do you say?",
        [
            "Share a few details, since you trust them",
            "Explain politely that you cannot talk about unannounced work",
            "Give a hint without saying anything specific",
            "Tell them, but ask them to keep it to themselves",
        ],
        1,
    ),
    _scenario(
        "ownership",
        "You notice a recurring problem in a process another team owns. What do you do?",
        [
            "Leave it, since the process belongs to another team",
            "Work around it in your own work without telling anyone",
            "Tell the owning team what you saw, with examples, and offer to help",
            "Mention it in a group chat so that people are aware",
        ],
        2,
    ),
    _scenario(
        "empathy",
        "A usually reliable teammate has seemed distracted and is falling behind. "
        "What do you do?",
        [
            "Check in with them privately and ask whether you can help",
            "Tell your manager that they are falling behind",
            "Leave it alone, since it is not your business",
            "Raise it at the team meeting so everyone can help",
        ],
        0,
    ),
    _scenario(
        "initiative",
        "You finish your assigned work early on a quiet afternoon. What do you do?",
        [
            "Leave early, since your work is done",
            "Wait until someone gives you more work",
            "Use the time to catch up on personal tasks",
            "Ask your team what would help most, or pick up something useful",
        ],
        3,
    ),
    _scenario(
        "integrity",
        "Your manager asks you to skip a required approval step to save time. What do you do?",
        [
            "Skip it, since your manager has asked you to",
            "Explain the risk and suggest a quicker way to get the approval",
            "Skip it but keep a note in case something goes wrong",
            "Refuse and report your manager without discussing it",
        ],
        1,
    ),
    _scenario(
        "decision_making",
        "You must decide something quickly but do not have all the information. "
        "What do you do?",
        [
            "Wait until you have every detail, however long it takes",
            "Go with your first instinct to save time",
            "Gather the key facts you can, decide, and be ready to adjust",
            "Ask someone else to make the decision",
        ],
        2,
    ),
]


def sample_psychometric_scenarios(count, *, rng=None, exclude=()):
    """Return up to ``count`` bank scenarios, numbered from 1, with different traits."""
    picked = _spread_sample(
        [{**scenario, "text_key": scenario["scenario"]} for scenario in PSYCHOMETRIC_SCENARIOS],
        count,
        _random(rng),
        group_key="trait",
        exclude=exclude,
    )
    scenarios = []
    for index, scenario in enumerate(picked, start=1):
        scenario = copy.deepcopy(scenario)
        del scenario["text_key"]
        scenario["id"] = index
        scenarios.append(scenario)
    return scenarios


# ============================================================================
#                              CODING PROBLEMS
# ============================================================================

CODING_PROBLEMS = [
    {
        "id": 1,
        "title": "Two Sum",
        "description": (
            "Given an array of integers `nums` and an integer `target`, return the indices "
            "of the two numbers that add up to `target`.\n\n"
            "Each input has exactly one solution, and you may not use the same element "
            "twice. Return the two indices in ascending order."
        ),
        "example": (
            "Input: nums = [2,7,11,15], target = 9\n"
            "Output: [0,1]\n"
            "Explanation: nums[0] + nums[1] == 9, so the answer is [0, 1]."
        ),
        "difficulty": "easy",
        "constraints": [
            "2 <= nums.length <= 10^4",
            "-10^9 <= nums[i] <= 10^9",
            "-10^9 <= target <= 10^9",
            "Only one valid answer exists",
        ],
        "hints": [
            "A brute-force approach checks every pair of numbers",
            "Can a hash map of the numbers you have seen make it faster?",
        ],
        "starter_code": {
            "python": "def two_sum(nums, target):\n    # Your code here\n    pass",
            "javascript": "function twoSum(nums, target) {\n    // Your code here\n}",
        },
        "test_cases": [
            {"input": "[2,7,11,15], 9", "expected": "[0,1]", "is_hidden": False},
            {"input": "[3,2,4], 6", "expected": "[1,2]", "is_hidden": False},
            {"input": "[3,3], 6", "expected": "[0,1]", "is_hidden": False},
            {"input": "[1,2,3,4,5], 9", "expected": "[3,4]", "is_hidden": True},
            {"input": "[-1,-2,-3,-4,-5], -8", "expected": "[2,4]", "is_hidden": True},
        ],
        "solution_approach": "Store each number's index in a hash map and look up target - n",
        "time_complexity": "O(n)",
        "space_complexity": "O(n)",
    },
    {
        "id": 4,
        "title": "Valid Palindrome",
        "description": (
            "A phrase is a palindrome if, after converting all uppercase letters to "
            "lowercase and removing every character that is not a letter or a digit, it "
            "reads the same forward and backward.\n\n"
            "Given a string `s`, return `true` if it is a palindrome and `false` otherwise."
        ),
        "example": (
            'Input: s = "A man, a plan, a canal: Panama"\n'
            "Output: true\n"
            'Explanation: "amanaplanacanalpanama" reads the same both ways.'
        ),
        "difficulty": "easy",
        "constraints": [
            "1 <= s.length <= 2 * 10^5",
            "s contains printable ASCII characters",
        ],
        "hints": [
            "Compare characters from both ends, skipping anything that is not a letter or "
            "a digit",
        ],
        "starter_code": {
            "python": "def is_palindrome(s):\n    # Your code here\n    pass",
            "javascript": "function isPalindrome(s) {\n    // Your code here\n}",
        },
        "test_cases": [
            {"input": '"A man, a plan, a canal: Panama"', "expected": "true",
             "is_hidden": False},
            {"input": '"race a car"', "expected": "false", "is_hidden": False},
            {"input": '" "', "expected": "true", "is_hidden": False},
            {"input": '"No lemon, no melon"', "expected": "true", "is_hidden": True},
            {"input": '"0P"', "expected": "false", "is_hidden": True},
            {"input": '"Was it a car or a cat I saw?"', "expected": "true", "is_hidden": True},
        ],
        "solution_approach": "Two pointers moving inward, skipping non-alphanumeric characters",
        "time_complexity": "O(n)",
        "space_complexity": "O(1)",
    },
    {
        "id": 5,
        "title": "Best Time to Buy and Sell Stock",
        "description": (
            "You are given an array `prices` where `prices[i]` is the price of a stock on "
            "day `i`.\n\n"
            "Choose one day to buy one share and a later day to sell it. Return the maximum "
            "profit you can make. If no profit is possible, return `0`."
        ),
        "example": (
            "Input: prices = [7,1,5,3,6,4]\n"
            "Output: 5\n"
            "Explanation: Buy on day 1 (price 1) and sell on day 4 (price 6)."
        ),
        "difficulty": "easy",
        "constraints": ["1 <= prices.length <= 10^5", "0 <= prices[i] <= 10^4"],
        "hints": ["Track the lowest price seen so far as you walk through the days"],
        "starter_code": {
            "python": "def max_profit(prices):\n    # Your code here\n    pass",
            "javascript": "function maxProfit(prices) {\n    // Your code here\n}",
        },
        "test_cases": [
            {"input": "[7,1,5,3,6,4]", "expected": "5", "is_hidden": False},
            {"input": "[7,6,4,3,1]", "expected": "0", "is_hidden": False},
            {"input": "[1,2]", "expected": "1", "is_hidden": False},
            {"input": "[2,4,1]", "expected": "2", "is_hidden": True},
            {"input": "[3,3,5,0,0,3,1,4]", "expected": "4", "is_hidden": True},
            {"input": "[5]", "expected": "0", "is_hidden": True},
        ],
        "solution_approach": "Keep the minimum price so far and the best profit against it",
        "time_complexity": "O(n)",
        "space_complexity": "O(1)",
    },
    {
        "id": 2,
        "title": "Valid Parentheses",
        "description": (
            "Given a string `s` containing just the characters '(', ')', '{', '}', '[' and "
            "']', determine if the input string is valid.\n\n"
            "An input string is valid if:\n"
            "1. Open brackets are closed by the same type of bracket.\n"
            "2. Open brackets are closed in the correct order.\n"
            "3. Every close bracket has a matching open bracket of the same type."
        ),
        "example": 'Input: s = "()[]{}"\nOutput: true\n\nInput: s = "(]"\nOutput: false',
        "difficulty": "medium",
        "constraints": ["0 <= s.length <= 10^4", "s consists of the characters ()[]{} only"],
        "hints": [
            "Use a stack to keep track of opening brackets",
            "When you meet a closing bracket, check that it matches the top of the stack",
        ],
        "starter_code": {
            "python": "def is_valid(s):\n    # Your code here\n    pass",
            "javascript": "function isValid(s) {\n    // Your code here\n}",
        },
        "test_cases": [
            {"input": '"()"', "expected": "true", "is_hidden": False},
            {"input": '"()[]{}"', "expected": "true", "is_hidden": False},
            {"input": '"(]"', "expected": "false", "is_hidden": False},
            {"input": '"([)]"', "expected": "false", "is_hidden": True},
            {"input": '"{[]}"', "expected": "true", "is_hidden": True},
            {"input": '""', "expected": "true", "is_hidden": True},
        ],
        "solution_approach": "Push opening brackets; pop and compare on each closing bracket",
        "time_complexity": "O(n)",
        "space_complexity": "O(n)",
    },
    {
        "id": 6,
        "title": "Longest Substring Without Repeating Characters",
        "description": (
            "Given a string `s`, return the length of the longest substring that contains "
            "no repeated characters."
        ),
        "example": (
            'Input: s = "abcabcbb"\n'
            "Output: 3\n"
            'Explanation: "abc" is the longest substring without a repeated character.'
        ),
        "difficulty": "medium",
        "constraints": [
            "0 <= s.length <= 5 * 10^4",
            "s consists of letters, digits, symbols and spaces",
        ],
        "hints": [
            "Keep a window of characters with no repeats and slide its start forward "
            "when a repeat appears",
        ],
        "starter_code": {
            "python": "def length_of_longest_substring(s):\n    # Your code here\n    pass",
            "javascript": "function lengthOfLongestSubstring(s) {\n    // Your code here\n}",
        },
        "test_cases": [
            {"input": '"abcabcbb"', "expected": "3", "is_hidden": False},
            {"input": '"bbbbb"', "expected": "1", "is_hidden": False},
            {"input": '"pwwkew"', "expected": "3", "is_hidden": False},
            {"input": '""', "expected": "0", "is_hidden": True},
            {"input": '"dvdf"', "expected": "3", "is_hidden": True},
            {"input": '"abba"', "expected": "2", "is_hidden": True},
            {"input": '" "', "expected": "1", "is_hidden": True},
        ],
        "solution_approach": "Sliding window with a map of each character's last position",
        "time_complexity": "O(n)",
        "space_complexity": "O(min(n, alphabet size))",
    },
    {
        "id": 7,
        "title": "Merge Intervals",
        "description": (
            "Given an array of intervals where `intervals[i] = [start, end]`, merge every "
            "overlapping interval and return the merged intervals sorted by start.\n\n"
            "Intervals that touch, such as [1,4] and [4,5], overlap."
        ),
        "example": (
            "Input: intervals = [[1,3],[2,6],[8,10],[15,18]]\n"
            "Output: [[1,6],[8,10],[15,18]]\n"
            "Explanation: [1,3] and [2,6] overlap, so they merge into [1,6]."
        ),
        "difficulty": "medium",
        "constraints": [
            "1 <= intervals.length <= 10^4",
            "0 <= start <= end <= 10^4",
        ],
        "hints": [
            "Sort the intervals by start first",
            "Then extend the last merged interval or start a new one",
        ],
        "starter_code": {
            "python": "def merge_intervals(intervals):\n    # Your code here\n    pass",
            "javascript": "function mergeIntervals(intervals) {\n    // Your code here\n}",
        },
        "test_cases": [
            {"input": "[[1,3],[2,6],[8,10],[15,18]]", "expected": "[[1,6],[8,10],[15,18]]",
             "is_hidden": False},
            {"input": "[[1,4],[4,5]]", "expected": "[[1,5]]", "is_hidden": False},
            {"input": "[[1,4],[0,4]]", "expected": "[[0,4]]", "is_hidden": True},
            {"input": "[[1,4],[2,3]]", "expected": "[[1,4]]", "is_hidden": True},
            {"input": "[[5,6],[1,2],[3,4]]", "expected": "[[1,2],[3,4],[5,6]]",
             "is_hidden": True},
            {"input": "[[1,10]]", "expected": "[[1,10]]", "is_hidden": True},
        ],
        "solution_approach": "Sort by start, then merge in a single pass",
        "time_complexity": "O(n log n)",
        "space_complexity": "O(n)",
    },
    {
        "id": 3,
        "title": "Merge K Sorted Lists",
        "description": (
            "You are given an array of `k` lists, each sorted in ascending order.\n\n"
            "Merge them into one sorted list and return it."
        ),
        "example": (
            "Input: lists = [[1,4,5],[1,3,4],[2,6]]\n"
            "Output: [1,1,2,3,4,4,5,6]"
        ),
        "difficulty": "hard",
        "constraints": [
            "k == lists.length",
            "0 <= k <= 10^4",
            "0 <= lists[i].length <= 500",
            "-10^4 <= lists[i][j] <= 10^4",
        ],
        "hints": [
            "A min-heap gives you the smallest head among the k lists",
            "Merging the lists in pairs (divide and conquer) also works",
        ],
        "starter_code": {
            "python": "def merge_k_lists(lists):\n    # Your code here\n    pass",
            "javascript": "function mergeKLists(lists) {\n    // Your code here\n}",
        },
        "test_cases": [
            {"input": "[[1,4,5],[1,3,4],[2,6]]", "expected": "[1,1,2,3,4,4,5,6]",
             "is_hidden": False},
            {"input": "[]", "expected": "[]", "is_hidden": False},
            {"input": "[[]]", "expected": "[]", "is_hidden": True},
            {"input": "[[1],[2],[3]]", "expected": "[1,2,3]", "is_hidden": True},
        ],
        "solution_approach": "Use a min-heap to take the smallest head among the k lists",
        "time_complexity": "O(N log k), where N is the total number of elements",
        "space_complexity": "O(k)",
    },
    {
        "id": 8,
        "title": "Trapping Rain Water",
        "description": (
            "Given `n` non-negative integers representing an elevation map where each bar "
            "is 1 wide, compute how much water it can trap after raining."
        ),
        "example": (
            "Input: height = [0,1,0,2,1,0,1,3,2,1,2,1]\n"
            "Output: 6"
        ),
        "difficulty": "hard",
        "constraints": ["0 <= height.length <= 2 * 10^4", "0 <= height[i] <= 10^5"],
        "hints": [
            "Water above a bar is limited by the tallest bars on its left and right",
            "Two pointers can track both maxima in one pass",
        ],
        "starter_code": {
            "python": "def trap(height):\n    # Your code here\n    pass",
            "javascript": "function trap(height) {\n    // Your code here\n}",
        },
        "test_cases": [
            {"input": "[0,1,0,2,1,0,1,3,2,1,2,1]", "expected": "6", "is_hidden": False},
            {"input": "[4,2,0,3,2,5]", "expected": "9", "is_hidden": False},
            {"input": "[]", "expected": "0", "is_hidden": True},
            {"input": "[2,0,2]", "expected": "2", "is_hidden": True},
            {"input": "[3,0,0,2,0,4]", "expected": "10", "is_hidden": True},
            {"input": "[5,4,1,2]", "expected": "1", "is_hidden": True},
        ],
        "solution_approach": "Two pointers with running left and right maxima",
        "time_complexity": "O(n)",
        "space_complexity": "O(1)",
    },
]


def pick_coding_problem(difficulty="medium", *, rng=None):
    """Return a copy of a random bank problem of ``difficulty`` (medium if unknown)."""
    choices = [problem for problem in CODING_PROBLEMS if problem["difficulty"] == difficulty]
    if not choices:
        choices = [problem for problem in CODING_PROBLEMS if problem["difficulty"] == "medium"]
    return copy.deepcopy(_random(rng).choice(choices))


# ============================================================================
#                           PER-ASSESSMENT ORDER
# ============================================================================

# Options that refer to the other options stay last, where they make sense.
_PINNED_OPTION = re.compile(r"\b(?:all|none|both|neither)\s+of\s+(?:the\s+)?(?:above|these)\b",
                            re.IGNORECASE)
# Options that name other options by letter ("Both A and B") only make sense
# in their original order.
_LETTER_REFERENCE = re.compile(r"\b[A-D]\s*(?:,|and|&|or)\s*[A-D]\b")


def _new_order(options, rng):
    """Return option indexes in a random order, keeping pinned options last."""
    texts = [str(option) for option in options]
    if any(_LETTER_REFERENCE.search(text) for text in texts):
        return list(range(len(texts)))
    pinned = [index for index, text in enumerate(texts) if _PINNED_OPTION.search(text)]
    free = [index for index in range(len(texts)) if index not in pinned]
    rng.shuffle(free)
    return free + pinned


def shuffle_mcq_options(questions, *, rng=None):
    """Return the MCQs with their options reordered and the answer key moved to match.

    Every question is shuffled on its own, so where one answer sits says
    nothing about another. A question whose answer key cannot be resolved
    keeps its order, so its grading never changes.
    """
    if not isinstance(questions, list):
        return questions
    rng = _random(rng)
    shuffled = []
    for question in questions:
        answer = resolve_correct_index(question)
        options = question.get("options") if isinstance(question, dict) else None
        if answer is None or not isinstance(options, list) or len(options) < 2:
            shuffled.append(question)
            continue
        order = _new_order(options, rng)
        shuffled.append({
            **question,
            "options": [options[index] for index in order],
            "correct_answer": str(options[answer]).strip(),
            "correct_index": order.index(answer),
        })
    return shuffled


def shuffle_scenario_options(scenarios, *, rng=None):
    """Return psychometric scenarios with options reordered and ``optimal_choice`` moved."""
    if not isinstance(scenarios, list):
        return scenarios
    rng = _random(rng)
    shuffled = []
    for scenario in scenarios:
        options = scenario.get("options") if isinstance(scenario, dict) else None
        optimal = scenario.get("optimal_choice") if isinstance(scenario, dict) else None
        if (
            not isinstance(options, list)
            or len(options) < 2
            or not isinstance(optimal, int)
            or isinstance(optimal, bool)
            or not 0 <= optimal < len(options)
        ):
            shuffled.append(scenario)
            continue
        order = _new_order(options, rng)
        shuffled.append({
            **scenario,
            "options": [options[index] for index in order],
            "optimal_choice": order.index(optimal),
        })
    return shuffled
