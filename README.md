# Django REST Framework Boilerplate

A reusable Django REST Framework starter template with JWT authentication, email OTP verification, password reset, PostgreSQL, Docker, API documentation, and optional Celery/Redis support.

## Features

- **Authentication:** Registration, email OTP verification, login, logout, and password reset
- **Database:** PostgreSQL
- **JWT Authentication:** Simple JWT
- **API Documentation:** Swagger UI and ReDoc
- **Docker:** Containerized development environment
- **Background Tasks:** Optional Celery and Redis
- **Testing:** Pytest and pytest-django
- **Code Quality:** Ruff
- **Health Checks:** API health and readiness endpoints

## Requirements

- [Docker Desktop](https://www.docker.com/products/docker-desktop/)
- Git

## Quick Start

### 1. Clone the Repository

```bash
git clone <YOUR_REPOSITORY_URL>
cd <YOUR_PROJECT_FOLDER>
```

Replace the placeholders with your repository URL and project folder name.

### 2. Configure Environment Variables

**Windows (PowerShell):**

```powershell
Copy-Item .env.example .env
```

**macOS / Linux:**

```bash
cp .env.example .env
```

Update `.env` with your required settings, including a secure `DJANGO_SECRET_KEY` and `POSTGRES_PASSWORD`.

### 3. Start the Application

```bash
docker compose up --build
```

The API will be available at:

`http://localhost:8000`

### 4. Create an Admin User

Open another terminal in the project directory and run:

```bash
docker compose exec api python manage.py createsuperuser
```

## API Endpoints

| Service         | URL                                     |
| --------------- | --------------------------------------- |
| Swagger UI      | http://localhost:8000/api/docs/         |
| ReDoc           | http://localhost:8000/api/redoc/        |
| Django Admin    | http://localhost:8000/admin/            |
| Health Check    | http://localhost:8000/api/health/       |
| Readiness Check | http://localhost:8000/api/health/ready/ |

## Common Commands

```bash
# Stop containers
docker compose down

# Apply database migrations
docker compose exec api python manage.py migrate

# Create migrations
docker compose exec api python manage.py makemigrations

# Run tests
docker compose run --rm -e DJANGO_SETTINGS_MODULE=config.settings.test api pytest

# Check code quality
docker compose exec api ruff check .

# View API logs
docker compose logs -f api
```

## Optional: Celery and Redis

Celery and Redis can be enabled for background tasks such as sending emails and processing time-consuming jobs.

Add the following configuration to `.env`:

```env
REDIS_URL=redis://redis:6379/0
CELERY_ENABLED=true
```

Start the application with the Celery profile:

```bash
docker compose --profile celery up --build
```

## Environment Configuration

All environment variables are documented in `.env.example`.

Before running the application, ensure that the required variables are configured correctly.

## Security Notes

- Never commit `.env` files, passwords, API keys, or secret credentials.
- Use a strong, unique `DJANGO_SECRET_KEY`.
- Configure `ALLOWED_HOSTS` and CORS appropriately.
- Use HTTPS and secure production settings before deployment.
- Configure a valid email provider for OTP verification and password reset.

## License

Add an appropriate license before distributing or reusing this template.

---

**Built with Django REST Framework** — a reusable foundation for starting new backend projects quickly.
