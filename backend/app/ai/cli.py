import argparse
import hashlib
import json
from pathlib import Path
import secrets
from time import sleep, monotonic
from uuid import UUID

from sqlalchemy import delete, func, select, text, update

from app.ai.configurations import get_configuration
from app.ai.datasets import (
    DEFAULT_SEED, SIZES, build_corpus, build_datasets, build_truth, read_datasets, validate_datasets, write_datasets, write_json,
)
from app.ai.documents import add_document, lock_catalog
from app.ai.indexing import catalog_digest, enqueue, ready_index
from app.ai.models import Chunk, Conversation, Document, IndexVersion, Profile, Run
from app.ai.router import health
from app.ai.schemas import DocumentCreate, IndexOut, Parameters
from app.config import settings
from app.database import SessionLocal
from app.errors import ApiError
from app.models import User
from app.security import passwords

ACCOUNTS = {
    "ai.admin": ("ADMIN", "QA", True),
    "ai.qa": ("EMPLOYEE", "QA", True),
    "ai.hr": ("EMPLOYEE", "HR", False),
    "ai.security": ("EMPLOYEE", "Security", False),
    "ai.dev": ("EMPLOYEE", "Development", False),
    "ai.support": ("EMPLOYEE", "IT Support", False),
    "ai.product": ("EMPLOYEE", "Product", False),
    "ai.management": ("EMPLOYEE", "Management", False),
}


def ensure_development():
    if settings.app_env != "development":
        raise RuntimeError("Учебные операции доступны только при APP_ENV=development")


def seed_documents(db, seed):
    lock_catalog(db)
    added = 0
    for payload in build_corpus(build_truth(seed)):
        data = DocumentCreate.model_validate(payload)
        current = db.scalar(select(Document).where(
            Document.document_code == data.document_code, Document.version == data.version,
        ))
        if current:
            if not current.synthetic or current.checksum != hashlib.sha256(data.content.encode()).hexdigest():
                raise RuntimeError(f"Конфликт {data.document_code} v{data.version}. Существующие данные сохранены.")
            continue
        add_document(db, data, synthetic=True)
        added += 1
    return added


def seed_accounts(db, folder):
    file = folder / "lab-accounts.json"
    previous = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
    credentials = previous.copy()
    for prefix, (role, department, qa) in ACCOUNTS.items():
        email = f"{prefix}@example.com"
        user = db.scalar(select(User).where(func.lower(User.email) == email))
        if user:
            profile = db.get(Profile, user.id)
            if not profile or not profile.lab_account:
                raise RuntimeError(f"Учебный адрес {email} уже занят. Права существующего аккаунта сохранены.")
            continue
        password = previous.get(email) or secrets.token_urlsafe(16)
        user = User(email=email, password_hash=passwords.hash(password))
        db.add(user)
        db.flush()
        db.add(Profile(user_id=user.id, lab_account=True, role=role, department=department, qa_access=qa))
        credentials[email] = password
    if credentials != previous:
        write_json(file, credentials)


def reset_lab(db):
    lock_catalog(db)
    db.execute(text("SELECT pg_advisory_xact_lock(51244, 2)"))
    if db.scalar(select(IndexVersion.id).where(IndexVersion.status.in_(("PROCESSING", "PENDING"))).limit(1)):
        raise RuntimeError("Дождитесь завершения активной индексации.")
    users = select(Profile.user_id).where(Profile.lab_account.is_(True))
    docs = select(Document.id).where(Document.synthetic.is_(True))
    db.execute(delete(Conversation).where(Conversation.user_id.in_(users)))
    db.execute(delete(Run).where(Run.user_id.in_(users)))
    db.execute(update(Profile).where(Profile.lab_account.is_(True)).values(fault_profile=None))
    db.execute(delete(Chunk).where(Chunk.document_id.in_(docs)))
    db.execute(update(IndexVersion).where(IndexVersion.target_document_id.in_(docs)).values(target_document_id=None))
    db.execute(delete(Document).where(Document.synthetic.is_(True)))
    db.execute(update(IndexVersion).where(IndexVersion.status == "READY").values(
        chunk_count=select(func.count(Chunk.id)).where(Chunk.index_version == IndexVersion.id).scalar_subquery(),
    ))
    db.execute(delete(IndexVersion).where(IndexVersion.status == "READY", IndexVersion.chunk_count == 0))


def wait_job(job_id, timeout):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        with SessionLocal() as db:
            job = db.get(IndexVersion, job_id)
            if job.status in ("READY", "FAILED"):
                print(IndexOut.model_validate(job).model_dump_json())
                return 0 if job.status == "READY" else 1
        sleep(1)
    raise RuntimeError(f"Задание {job_id} ещё выполняется. Проверьте /api/v1/ai/indexing-jobs/{job_id}")


def main():
    parser = argparse.ArgumentParser(description="Служебные команды TaskFlow AI")
    parser.add_argument("command", choices=[
        "generate-corpus", "generate-dataset", "validate-dataset", "seed-knowledge-base",
        "index-knowledge-base", "rebuild-index", "check-ai-health", "reset-ai-lab",
    ])
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--output", type=Path, default=Path.home() / "ai-artifacts")
    parser.add_argument("--accounts", action="store_true")
    parser.add_argument("--wait", type=float, default=0, metavar="SECONDS")
    parser.add_argument("--configuration-id", type=UUID)
    parser.add_argument("--confirm-local-reset", action="store_true")
    args = parser.parse_args()
    command = args.command
    try:
        if command in {"generate-corpus", "generate-dataset", "validate-dataset"}:
            truth = build_truth(args.seed)
            if command == "generate-corpus":
                corpus = build_corpus(truth)
                write_json(args.output / "ground_truth.json", truth)
                write_json(args.output / "corpus.json", corpus)
                print(json.dumps({"logical_documents": len({row["document_code"] for row in corpus}),
                                  "versions": len(corpus), "seed": args.seed}))
            elif command == "generate-dataset":
                datasets = build_datasets(truth, args.seed)
                write_datasets(args.output / "datasets", datasets)
                print(json.dumps({name: len(cases) for name, cases in datasets.items()}))
            else:
                entries = read_datasets(args.output / "datasets")
                canonical = {case["case_id"]: case for cases in build_datasets(truth, args.seed).values() for case in cases}
                errors = validate_datasets(entries, truth, canonical)
                for name, count in SIZES.items():
                    expected = min(count, sum(1 for id in canonical if id.startswith(name.upper() + "-")))
                    if len(entries[name]) < expected:
                        errors.append(f"{name}: неполный набор")
                print(json.dumps({"counts": {name: len(cases) for name, cases in entries.items()}, "errors": errors},
                                 ensure_ascii=False))
                return bool(errors)
            return 0

        with SessionLocal() as db:
            if command == "check-ai-health":
                result = health(None, db)
                print(result.model_dump_json())
                return int(result.status != "ok")
            ensure_development()
            if command == "seed-knowledge-base":
                added = seed_documents(db, args.seed)
                if args.accounts:
                    seed_accounts(db, args.output)
                db.commit()
                print(json.dumps({"inserted": added, "seed": args.seed}))
                return 0
            if command == "reset-ai-lab":
                if not args.confirm_local_reset:
                    parser.error("Для сброса синтетического корпуса укажите --confirm-local-reset")
                reset_lab(db)
                db.commit()
                print("Учебный корпус и запуски учебных аккаунтов сброшены.")
                return 0
            configuration = get_configuration(db, args.configuration_id)
            params = Parameters.model_validate(configuration.parameters)
            if command == "index-knowledge-base":
                existing = ready_index(db, params)
                if existing and existing.corpus_version == catalog_digest(db):
                    print(IndexOut.model_validate(existing).model_dump_json())
                    return 0
            if not settings.ai_enabled:
                raise RuntimeError("Установите AI_ENABLED=true и запустите backend, чтобы обрабатывать задания")
            job = enqueue(db, params)
            print(IndexOut.model_validate(job).model_dump_json())
            return wait_job(job.id, args.wait) if args.wait else 0
    except (ApiError, RuntimeError, OSError, ValueError) as error:
        print(error.message if isinstance(error, ApiError) else str(error))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
