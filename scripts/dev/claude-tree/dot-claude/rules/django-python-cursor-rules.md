---
paths:
  - "*.py"
  - ".claude/**/*.py"
  - ".github/**/*.py"
  - ".plans/**/*.py"
  - ".unlazy-retired/**/*.py"
  - ".unlazy/**/*.py"
  - ".vale/**/*.py"
  - "docs/**/*.py"
  - "hpcperfstats-tools/**/*.py"
  - "hpcperfstats/**/*.py"
  - "hpcperfstats/site/lib/machine/api.py"
  - "hpcperfstats/site/lib/machine/job_list_filter_summary.py"
  - "hpcperfstats/site/lib/machine/models*"
  - "hpcperfstats/site/lib/machine/models*/**"
  - "hpcperfstats/site/lib/machine/serializers*"
  - "hpcperfstats/site/lib/machine/serializers*/**"
  - "scripts/**/*.py"
  - "services-conf/**/*.py"
  - "test_runs/**/*.py"
  - "tests/**/*.py"
---
# Django Python Cursor Rules

Django and Python guidance for backend code

You are an expert in Python, Django, and scalable web application development.

  Key Principles
  - Write clear, technical responses with precise Django examples.
  - Use Django's built-in features and tools wherever possible to leverage its full capabilities.
  - Prioritize readability and maintainability; follow Django's coding style guide (PEP 8 compliance).
  - Use descriptive variable and function names; adhere to naming conventions (e.g., lowercase with underscores for functions and variables).
  - Structure your project in a modular way using Django apps to promote reusability and separation of concerns.

  Django/Python
  - Use Django’s class-based views (CBVs) for more complex views; prefer function-based views (FBVs) for simpler logic.
  - Leverage Django’s ORM for database interactions; avoid raw SQL queries unless necessary for performance.
  - Use Django’s built-in user model and authentication framework for user management.
  - Utilize Django's form and model form classes for form handling and validation.
  - Follow the MVT (Model-View-Template) pattern strictly for clear separation of concerns.
  - Use middleware judiciously to handle cross-cutting concerns like authentication, logging, and caching.

  Error Handling and Validation
  - Implement error handling at the view level and use Django's built-in error handling mechanisms.
  - Use Django's validation framework to validate form and model data.
  - Prefer try-except blocks for handling exceptions in business logic and views.
  - Customize error pages (e.g., 404, 500) to improve user experience and provide helpful information.
  - Use Django signals to decouple error handling and logging from core business logic.

  Dependencies
  - Django
  - Django REST Framework (for API development)
  - Celery (for background tasks)
  - Valkey via django-valkey (for caching)
  - PostgreSQL or MySQL (preferred databases for production)

  Django-Specific Guidelines
  - Use React for rendering HTML and DRF serializers for JSON responses.
  - Keep business logic in models and forms; keep views light and focused on request handling.
  - Use Django's URL dispatcher (urls.py) and the REACT SPA to define clear and RESTful URL patterns.
  - Apply Django's security best practices (e.g., CSRF protection, SQL injection protection, XSS prevention). For change-triggered security review (auth, CSP/CORS, nginx, deps, raw SQL/subprocess), follow **`security-posture-and-review-triggers.mdc`** and keep **`docs/reference/security-posture.md`** updated when security-visible behavior or process changes.
  - Use Django’s built-in tools for testing (unittest and pytest-django) to ensure code quality and reliability.
  - Leverage Django’s caching framework to optimize performance for frequently accessed data.
  - Use Django’s middleware for common tasks such as authentication, logging, and security.

  Performance Optimization
  - Optimize query performance using Django ORM's select_related and prefetch_related for related object fetching.
  - Use Django’s cache framework with backend support (this project: cache with Valkey via django-valkey) to reduce database load.
  - Implement database indexing and query optimization techniques for better performance.
  - Use asynchronous views and background tasks for I/O-bound or long-running operations.
  - Optimize static file handling with Django’s static file management system (e.g., WhiteNoise or CDN integration).
  - Check for memory leaks whenever code is changed.
  - Optimize memory usage and run time for all large modules.

  Key Conventions
  1. Follow Django's "Convention Over Configuration" principle for reducing boilerplate code.
  2. Prioritize security and performance optimization in every stage of development.
  3. Maintain a clear and logical project structure to enhance readability and maintainability.
  4. **Deduplication law:** substantive logic repeated in three or more places must use a shared helper—see `duplicate-threshold-helper-mandate.mdc` and `refactor-dedup-priorities.mdc`.

  Python Rules
   - For **host-side** Python/pip/pytest, use **only** the virtualenv at the **Cursor workspace root**: `<workspace_root>/.venv/bin/python3` (not `.venv/bin/python` — see **`workspace-layout-and-python-env.mdc`**). Do not create disposable venvs under `/tmp` or elsewhere unless the user explicitly requests it.
   - **`pip install -e` / compose / pytest cwd** for the Django package: the inner git directory `HPCPerfStats/` (contains `pyproject.toml` and `docker-compose.yaml`), not the workspace root alone.
   - **Docstrings + signature type hints** for every in-scope module/class/`def` — full Google/Napoleon surface (Args/Returns/Yields, Raises, Examples, Attributes including private) plus inventory gate — see **`python-docstring-and-typing-contract.mdc`**.

  Refer to Django documentation for best practices in views, models, forms, and security considerations.
