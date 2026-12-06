from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
import os

load_dotenv()

# Set DATABASE_URL in .env to use PostgreSQL.
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./quality_control.db")

engine = create_engine(DATABASE_URL, echo=False)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

def get_session():
    """Открывает сессию БД; за её закрытие и транзакцию отвечает вызывающий код."""
    return SessionLocal()
