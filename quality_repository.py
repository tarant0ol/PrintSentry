"""Маршрут симуляции. Транзакцией управляет вызывающая сторона."""
import json
from datetime import datetime

from sqlalchemy import func, select, text
import curing_profile

from models import (
    DetectedDefects, InspectionTasks, OrderProducts, PredictedDefects, ProductionStages,
    ProductionTasks, QualityChecks, QualityResults, RiskEvidence, StageRiskAssessments,
    EquipmentParameters, StageRequirements,
)
from quality_engine import compare, DEVIATION, OK, RULES_VERSION, UNKNOWN

TAG = "[PrintSentry:simulation:v1] "
STAGES = ("3D-печать", "Промывка", "Сушка", "УФ-отверждение")
OPEN, TAKEN, DECLINED, DONE = "Назначено", "В работе", "Отказ от осмотра", "Осмотр завершён"
OUTCOMES = ("Passed", "Passed with remarks", "Failed", "Requires reinspection")


def single_tasks(session):
    """Возвращает задания для позиций заказа с одним экземпляром."""
    return session.scalars(select(ProductionTasks).join(OrderProducts)
                           .where(OrderProducts.quantity == 1).order_by(ProductionTasks.task_id)).all()


def history(session, task_id):
    """Возвращает проверки симуляции выбранного задания в порядке создания."""
    return session.scalars(select(QualityChecks).join(ProductionStages)
                           .where(ProductionStages.task_id == task_id,
                                  QualityChecks.comment.startswith(TAG))
                           .order_by(QualityChecks.check_id)).all()


def details(check):
    """Читает сохранённый снимок из комментария проверки симуляции."""
    return json.loads(check.comment[len(TAG):])


def save_details(check, data):
    """Записывает помеченный снимок решения в комментарий проверки."""
    check.comment = TAG + json.dumps(data, ensure_ascii=False)


def route(session, task_id, lock=False):
    """Возвращает стадии, историю, текущую стадию и признак паузы; при lock блокирует задание в транзакции."""
    stmt = select(ProductionTasks).where(ProductionTasks.task_id == task_id)
    if lock:
        stmt = stmt.with_for_update()
    task = session.scalars(stmt).one()
    if not task.order_product or task.order_product.quantity != 1:
        raise ValueError("Маршрут доступен только для позиции с одним экземпляром.")
    stages = sorted(task.production_stages, key=lambda s: STAGES.index(s.stage_name)
                    if s.stage_name in STAGES else len(STAGES))
    if tuple(s.stage_name for s in stages) != STAGES:
        raise ValueError("Не удалось однозначно определить четыре стадии маршрута.")
    checks = history(session, task_id)
    completed = {c.stage_id for c in checks if details(c)["source"] == "auto"}
    current = next((s for s in stages if s.stage_id not in completed), None)
    blocked = any(details(c)["state"] in (OPEN, TAKEN) or
                  (c.result and c.result.name == "Failed") for c in checks)
    return stages, checks, current, blocked


def prepare_curing(session, task_id, assignment_id):
    """Фиксирует учебные диапазоны пустого назначения до начала стадии в транзакции вызывающего кода."""
    stages, checks, _, _ = route(session, task_id, lock=True)
    stage = next(s for s in stages if s.stage_name == curing_profile.OPERATION)
    assignment = next((a for a in stage.stage_equipment if a.stage_equipment_id == assignment_id), None)
    if not assignment:
        raise ValueError("Назначение оборудования не принадлежит дозасветке этого задания.")
    if any(details(c).get("assignment") == assignment_id and details(c)["source"] == "profile"
           for c in checks):
        return
    if (stage.start_time or stage.end_time or assignment.start_time or assignment.end_time
            or assignment.stage_requirements or assignment.stage_parameters):
        raise ValueError("Назначение уже содержит историю или требования; они не будут изменены.")
    profile = curing_profile.describe(stage, assignment)
    if not profile["версия"]:
        raise ValueError("Нет учебного профиля для этой конфигурации.")
    type_id = assignment.equipment.equipment_model.equipment_type_id
    if type_id is None:
        raise ValueError("Не задан тип оборудования.")
    parameters = session.scalars(select(EquipmentParameters).where(
        EquipmentParameters.equipment_type_id == type_id)).all()
    requirements = []
    now = datetime.now()
    for name, (unit, low, high) in profile["диапазоны"].items():
        matches = [p for p in parameters if p.name == name and p.unit and p.unit.designation == unit]
        if len(matches) != 1:
            raise ValueError(f"Нет однозначного параметра {name} ({unit}) для данного оборудования.")
        requirements.append(StageRequirements(equipment_parameter=matches[0], min_value=low,
                                              max_value=high, time=now))
    assignment.stage_requirements.extend(requirements)
    new_check(session, stage, "profile", "Профиль зафиксирован", assignment=assignment_id, profile=profile)
    session.flush()


def assigned_profile(stage, assignment):
    """Читает сохранённую версию; для прежних назначений возвращает описание исторических требований."""
    for check in stage.quality_checks:
        if (check.comment or "").startswith(TAG):
            data = details(check)
            if data["source"] == "profile" and data["assignment"] == assignment.stage_equipment_id:
                return data["profile"]
    profile = curing_profile.describe(stage, assignment)
    profile.pop("диапазоны")
    profile["версия"] = "demo-cure-c2-v1" if profile["версия"] and assignment.stage_requirements else None
    profile["источник"] = "Ранее записанные требования стадии, не назначены каталогом"
    return profile


def assess(stage):
    """Сравнивает доступные к завершению стадии измерения с требованиями и возвращает основания оценки."""
    rows = []
    for assignment in stage.stage_equipment:
        profile = assigned_profile(stage, assignment) if stage.stage_name == curing_profile.OPERATION else None
        units = curing_profile.PARAMETERS
        if profile and "диапазоны" in profile:
            units = {name: spec[0] for name, spec in profile["диапазоны"].items()}
        if profile and not profile["версия"]:
            rows.append({"статус": UNKNOWN, "причина": "Нет применимого профиля или зафиксированных требований",
                         "профиль": profile, "назначение": assignment.stage_equipment_id})
            continue
        groups = {}
        for collection, key in ((assignment.stage_requirements, "limits"),
                                (assignment.stage_parameters, "values")):
            for record in collection:
                if profile and key == "limits" and (not stage.start_time or
                        (record.time and record.time > stage.start_time)):
                    continue
                if record.time and record.time > stage.end_time:
                    continue
                group = groups.setdefault(record.equipment_parameter_id, {"limits": [], "values": []})
                group[key].append(record)
        if not groups:
            rows.append({"статус": UNKNOWN, "причина": "Нет профиля для назначения оборудования",
                         "назначение": assignment.stage_equipment_id})
        seen_names = set()
        for group in groups.values():
            limits, values = group["limits"], group["values"]
            parameter = (limits or values)[0].equipment_parameter
            unit = parameter.unit.designation if parameter and parameter.unit else None
            name = parameter.name if parameter else None
            seen_names.add(name)
            bounds = [(str(r.min_value), str(r.max_value)) for r in limits]
            for sample in values or [None]:
                value = sample.value if sample else None
                status, reason = compare(value, bounds, unit)
                if profile and name in units and unit != units[name]:
                    status, reason = UNKNOWN, "Единица измерения не совпадает с профилем"
                if (sample and not sample.time) or any(not r.time for r in limits):
                    status, reason = UNKNOWN, "Неизвестно время измерения или требования"
                candidates = {}
                if status == DEVIATION and parameter:
                    candidates = {d.defect_type_id: d.defect_type.name or f"Тип №{d.defect_type_id}" for d in parameter.defect_parameters
                                  if d.defect_type is not None}
                rows.append({"параметр": name, "факт": value,
                             **({"профиль": profile} if profile else {}),
                             "границы": bounds, "единица": unit, "статус": status, "причина": reason,
                             "измерение": sample.stage_parameter_id if sample else None,
                             "требование": limits[0].stage_requirement_id if len(limits) == 1 else None,
                             "возможные дефекты": candidates})
        if profile:
            for name in sorted(units.keys() - seen_names):
                rows.append({"параметр": name, "статус": UNKNOWN, "профиль": profile,
                             "причина": "Обязательный параметр профиля отсутствует"})
    return rows or [{"статус": UNKNOWN, "причина": "Нет профиля стадии"}]


def new_check(session, stage, source, state, **fields):
    """Добавляет проверку в сессию и создаёт задание на осмотр, если он назначен."""
    check = QualityChecks(stage=stage, check_date=datetime.now())
    save_details(check, {"source": source, "state": state, **fields})
    session.add(check)
    if state == OPEN:
        check.inspection_tasks.append(InspectionTasks(created_at=check.check_date))
    return check


def advance(session, task_id, stage_id):
    """Оценивает завершение текущей стадии; повторное событие не создаёт вторую проверку."""
    _, checks, current, blocked = route(session, task_id, lock=True)
    if any(c.stage_id == stage_id and details(c)["source"] == "auto" for c in checks):
        return
    if blocked or not current or current.stage_id != stage_id or not current.end_time:
        raise ValueError("Переход закрыт или нет события завершения стадии.")
    rows = assess(current)
    state = OPEN if any(row["статус"] != OK for row in rows) else "Осмотр не назначен"
    check = new_check(session, current, "auto", state, evidence=rows, version=RULES_VERSION)
    assessment = StageRiskAssessments(rule_version=RULES_VERSION, assessed_at=current.end_time)
    check.stage_risk_assessments.append(assessment)
    predicted = set()
    for row in rows:
        if row.get("требование") or row.get("измерение"):
            assessment.risk_evidence.append(RiskEvidence(stage_requirement_id=row.get("требование"),
                                                         stage_parameter_id=row.get("измерение")))
        predicted.update(row.get("возможные дефекты", {}))
    if predicted:
        # The supplied PostgreSQL schema has neither identity nor default on this PK.
        # Serialize allocation across stages, including writers outside this player.
        if session.get_bind().dialect.name == "postgresql":
            session.execute(text("LOCK TABLE predicted_defects IN SHARE ROW EXCLUSIVE MODE"))
        last_id = session.scalar(select(func.max(PredictedDefects.predicted_defect_id))) or 0
        for offset, defect_id in enumerate(sorted(predicted), start=1):
            assessment.predicted_defects.append(PredictedDefects(
                predicted_defect_id=last_id + offset, defect_type_id=defect_id))


def finish(session, check, employee, outcome, defect_ids, note):
    """Закрывает осмотр с решением или отказом; при необходимости назначает повторный осмотр."""
    data = details(check)
    if data["state"] not in (OPEN, TAKEN):
        raise ValueError("Задание уже закрыто.")
    if not employee or (outcome == DECLINED and (not note.strip() or defect_ids)):
        raise ValueError("Для отказа укажите причину без регистрации дефекта.")
    if outcome == "Passed" and defect_ids:
        raise ValueError("Для зарегистрированного дефекта выберите иной результат.")
    if outcome == "Failed" and not defect_ids:
        raise ValueError("Для брака укажите обнаруженный тип дефекта.")
    if outcome != DECLINED:
        if outcome not in OUTCOMES:
            raise ValueError("Неизвестный результат.")
        check.result = session.scalars(select(QualityResults).where(QualityResults.name == outcome)).one()
    for defect_id in set(defect_ids):
        check.detected_defects.append(DetectedDefects(defect_type_id=defect_id, description=note))
    check.employee_id = employee
    check.inspection_tasks[0].closed_at = datetime.now()
    save_details(check, {**data, "state": DECLINED if outcome == DECLINED else DONE, "note": note})
    if outcome == "Requires reinspection":
        new_check(session, check.stage, "repeat", OPEN, previous=check.check_id)


def inspect(session, task_id, check_id, employee, outcome, defect_ids, note):
    """Принимает или закрывает задание на осмотр под блокировкой производственного задания."""
    _, checks, _, _ = route(session, task_id, lock=True)
    check = next((c for c in checks if c.check_id == check_id), None)
    if check is None:
        raise ValueError("Задание не найдено.")
    if outcome == TAKEN:
        data = details(check)
        if data["state"] != OPEN:
            raise ValueError("Задание уже принято или закрыто.")
        check.employee_id = employee
        save_details(check, {**data, "state": TAKEN})
    else:
        finish(session, check, employee, outcome, defect_ids, note)


def report(session, task_id, stage_id, employee, outcome, defect_ids, note, token):
    """Регистрирует ручное наблюдение и итог осмотра; повтор запроса с тем же токеном игнорируется."""
    stages, checks, current, _ = route(session, task_id, lock=True)
    if any(details(c).get("request") == token for c in checks):
        return
    visible = stages[:stages.index(current) + 1] if current else stages
    stage = next((s for s in visible if s.stage_id == stage_id), None)
    if not stage or not stage.start_time or not defect_ids or not note.strip() or outcome not in OUTCOMES[1:]:
        raise ValueError("Выберите начатую стадию, тип наблюдаемого дефекта, результат и опишите наблюдение.")
    check = new_check(session, stage, "manual", OPEN, request=token)
    session.flush()
    finish(session, check, employee, outcome, defect_ids, note)
