import os
import shutil
from fastapi import FastAPI, Depends, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import select, func
from db import Base, engine, get_db
from models import Block, Topic, Document, Question, Option, Attempt, AttemptAnswer

UPLOAD_DIR = "./uploads"
os.makedirs(UPLOAD_DIR, exist_ok=True)

app = FastAPI(title="TAI Exam Simulator")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

Base.metadata.create_all(bind=engine)

def seed_blocks_topics(db: Session):
    existing = db.execute(select(func.count(Block.id))).scalar_one()
    if existing and existing > 0:
        return
    # Creamos 20 preguntas demo para Bloque 1 sin tema (topic_id=None)
    for i in range(1, 21):
        q = Question(
            block_id=1,
            topic_id=None,
            statement=f"[DEMO] Pregunta {i}: ¿Qué hace HTTP?",
            explanation="HTTP es un protocolo de comunicación usado para la transferencia de recursos en la web (cliente-servidor)."
        )
        q.options.append(Option(text="Es un protocolo web de transferencia", is_correct=True))
        q.options.append(Option(text="Es un lenguaje de programación", is_correct=False))
        q.options.append(Option(text="Es un sistema operativo", is_correct=False))
        q.options.append(Option(text="Es una base de datos", is_correct=False))
        db.add(q)

    db.commit()

@app.on_event("startup")
def on_startup():
    with next(get_db()) as db:
        seed_blocks_topics(db)
         seed_demo_questions(db)

@app.get("/blocks")
def list_blocks(db: Session = Depends(get_db)):
    return db.execute(select(Block)).scalars().all()

@app.get("/blocks/{block_id}/topics")
def list_topics(block_id: int, db: Session = Depends(get_db)):
    topics = db.execute(select(Topic).where(Topic.block_id == block_id)).scalars().all()
    return topics

@app.post("/topics/{topic_id}/documents")
def upload_document(topic_id: int, file: UploadFile = File(...), db: Session = Depends(get_db)):
    topic = db.get(Topic, topic_id)
    if not topic:
        raise HTTPException(status_code=404, detail="Tema no encontrado")

    safe_name = file.filename.replace("/", "_").replace("\\", "_")
    stored_path = os.path.join(UPLOAD_DIR, f"{topic_id}_{safe_name}")

    with open(stored_path, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)

    doc = Document(topic_id=topic_id, filename=safe_name, stored_path=stored_path)
    db.add(doc)
    db.commit()
    db.refresh(doc)
    return doc

@app.get("/topics/{topic_id}/documents")
def list_documents(topic_id: int, db: Session = Depends(get_db)):
    return db.execute(select(Document).where(Document.topic_id == topic_id)).scalars().all()

@app.post("/questions")
def create_question(payload: dict, db: Session = Depends(get_db)):
    """
    payload ejemplo:
    {
      "block_id": 1,
      "topic_id": 2,
      "statement": "¿Qué es ...?",
      "explanation": "La respuesta correcta es ... porque ...",
      "options": [
        {"text":"A ...", "is_correct": false},
        {"text":"B ...", "is_correct": true},
        {"text":"C ...", "is_correct": false},
        {"text":"D ...", "is_correct": false}
      ]
    }
    """
    required = ["block_id", "statement", "explanation", "options"]
    for r in required:
        if r not in payload:
            raise HTTPException(status_code=400, detail=f"Falta campo: {r}")

    opts = payload["options"]
    if len(opts) < 2:
        raise HTTPException(status_code=400, detail="Mínimo 2 opciones")
    if sum(1 for o in opts if o.get("is_correct")) != 1:
        raise HTTPException(status_code=400, detail="Debe haber exactamente 1 opción correcta")

    q = Question(
        block_id=payload["block_id"],
        topic_id=payload.get("topic_id"),
        statement=payload["statement"],
        explanation=payload["explanation"]
    )
    for o in opts:
        q.options.append(Option(text=o["text"], is_correct=bool(o.get("is_correct"))))

    db.add(q)
    db.commit()
    db.refresh(q)
    return {"id": q.id}

@app.post("/simulations/start")
def start_simulation(payload: dict, db: Session = Depends(get_db)):
    """
    payload:
    {
      "block_id": 1,
      "topic_id": 2   // opcional; si no viene, toma todo el bloque
    }
    """
    if "block_id" not in payload:
        raise HTTPException(status_code=400, detail="Falta block_id")

    block_id = int(payload["block_id"])
    topic_id = payload.get("topic_id")
    if topic_id is not None:
        topic_id = int(topic_id)

    q_stmt = select(Question).where(Question.block_id == block_id)
    if topic_id is not None:
        q_stmt = q_stmt.where(Question.topic_id == topic_id)

    # Aleatorio: 20 preguntas distintas
    q_stmt = q_stmt.order_by(func.random()).limit(20)
    questions = db.execute(q_stmt).scalars().all()

    if len(questions) < 20:
        raise HTTPException(
            status_code=400,
            detail=f"No hay suficientes preguntas: {len(questions)} disponibles (se necesitan 20)."
        )

    attempt = Attempt(block_id=block_id, topic_id=topic_id, total_questions=20, score=0)
    db.add(attempt)
    db.commit()
    db.refresh(attempt)

    # Entregamos preguntas + opciones (barajadas en cliente o en servidor)
    response_questions = []
    for q in questions:
        opts = list(q.options)
        # Nota: barajado real lo hace el cliente; aquí lo dejamos tal cual
        response_questions.append({
            "id": q.id,
            "statement": q.statement,
            "options": [{"id": o.id, "text": o.text} for o in opts],
        })

    return {"attempt_id": attempt.id, "questions": response_questions}

@app.post("/simulations/answer")
def submit_answer(payload: dict, db: Session = Depends(get_db)):
    """
    payload:
    {
      "attempt_id": 10,
      "question_id": 55,
      "selected_option_id": 222
    }
    """
    for k in ["attempt_id", "question_id", "selected_option_id"]:
        if k not in payload:
            raise HTTPException(status_code=400, detail=f"Falta {k}")

    attempt = db.get(Attempt, int(payload["attempt_id"]))
    if not attempt:
        raise HTTPException(status_code=404, detail="Attempt no encontrado")

    q = db.get(Question, int(payload["question_id"]))
    if not q:
        raise HTTPException(status_code=404, detail="Pregunta no encontrada")

    selected = db.get(Option, int(payload["selected_option_id"]))
    if not selected or selected.question_id != q.id:
        raise HTTPException(status_code=400, detail="Opción inválida para esta pregunta")

    correct_option = None
    for o in q.options:
        if o.is_correct:
            correct_option = o
            break

    is_correct = bool(selected.is_correct)

    db.add(AttemptAnswer(
        attempt_id=attempt.id,
        question_id=q.id,
        selected_option_id=selected.id,
        is_correct=is_correct
    ))

    if is_correct:
        attempt.score += 1

    db.commit()

    return {
        "is_correct": is_correct,
        "correct_option_id": correct_option.id if correct_option else None,
        "explanation": None if is_correct else q.explanation
    }

@app.post("/simulations/finish")
def finish_simulation(payload: dict, db: Session = Depends(get_db)):
    if "attempt_id" not in payload:
        raise HTTPException(status_code=400, detail="Falta attempt_id")
    attempt = db.get(Attempt, int(payload["attempt_id"]))
    if not attempt:
        raise HTTPException(status_code=404, detail="Attempt no encontrado")
    return {
        "attempt_id": attempt.id,
        "score": attempt.score,
        "total": attempt.total_questions
    }
@app.post("/import/questions")
def import_questions(payload: list, db: Session = Depends(get_db)):
    created = 0
    for item in payload:
        opts = item.get("options", [])
        if sum(1 for o in opts if o.get("is_correct")) != 1:
            continue

        q = Question(
            block_id=item["block_id"],
            topic_id=item.get("topic_id"),
            statement=item["statement"],
            explanation=item["explanation"]
        )
        for o in opts:
            q.options.append(Option(text=o["text"], is_correct=bool(o.get("is_correct"))))

        db.add(q)
        created += 1

    db.commit()
    return {"created": created}
