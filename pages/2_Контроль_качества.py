from uuid import uuid4

import streamlit as st
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from database import get_session
from models import DefectType, Employees, QualityChecks
import quality_repository as repo
import curing_profile

st.set_page_config(page_title="Контроль качества", layout="wide")
st.title("Контроль качества")

RESULTS = {"Passed": "Продолжить — дефектов не обнаружено",
           "Passed with remarks": "Продолжить с замечаниями", "Failed": "Брак — остановить маршрут",
           "Requires reinspection": "Назначить повторный осмотр",
           repo.DECLINED: "Отказаться от осмотра и продолжить"}


def action(function, *args):
    """Выполняет действие в транзакции и обновляет страницу только после успешной записи."""
    try:
        with get_session() as writer, writer.begin():
            function(writer, *args)
    except ValueError as exc:
        st.error(str(exc))
        return
    except SQLAlchemyError:
        st.error("Не удалось сохранить операцию. Изменения не применены; обновите страницу.")
        return
    st.rerun()


def form(key, employees, defects, manual=False):
    """Показывает форму осмотра и возвращает заполненные данные после отправки."""
    with st.form(key):
        operator = st.selectbox("Оператор", employees, format_func=employees.get, index=None)
        found = st.multiselect("Обнаруженные дефекты", defects, format_func=defects.get)
        options = repo.OUTCOMES[1:] if manual else (*repo.OUTCOMES, repo.DECLINED)
        result = st.selectbox("Решение оператора", options, format_func=RESULTS.get, index=None)
        note = st.text_area("Наблюдение или причина отказа")
        submitted = st.form_submit_button("Зарегистрировать дефект" if manual else "Сохранить решение")
    if submitted:
        if operator is None or result is None:
            st.error("Укажите оператора и решение.")
        else:
            return operator, result, found, note


def replay(session):
    """Показывает маршрут одной детали и доступные оператору действия на текущей стадии."""
    st.caption("Симуляция одной детали по историческим данным. Производственные статусы не меняются.")
    tasks = {t.task_id: f"Заказ №{t.order_product.order_id} · позиция №{t.order_product_id} · задание №{t.task_id}"
             for t in repo.single_tasks(session)}
    if not tasks:
        st.info("Нет производственных заданий для позиций с одним экземпляром.")
        return
    task_id = st.selectbox("Проигрываемая позиция (1 экземпляр)", tasks, format_func=tasks.get)
    stages, checks, current, blocked = repo.route(session, task_id)
    curing = next(stage for stage in stages if stage.stage_name == curing_profile.OPERATION)
    if not curing.start_time and not curing.end_time:
        for assignment in curing.stage_equipment:
            if assignment.start_time or assignment.end_time or assignment.stage_requirements or assignment.stage_parameters:
                continue
            candidate = curing_profile.describe(curing, assignment)
            with st.expander(f"Подготовить дозасветку · назначение №{assignment.stage_equipment_id}"):
                if candidate["версия"]:
                    st.caption(f"{candidate['версия']} · {candidate['установка']} · {candidate['материал']} · "
                               f"{candidate['источник']}")
                    for name, (unit, low, high) in candidate["диапазоны"].items():
                        st.write(f"{name}: {low}–{high} {unit}")
                    if st.button("Зафиксировать учебные требования", key=f"prepare-{assignment.stage_equipment_id}"):
                        action(repo.prepare_curing, task_id, assignment.stage_equipment_id)
                else:
                    st.info("Для этой конфигурации нет учебного профиля.")
    employees = {e.employee_id: e.full_name or f"Сотрудник №{e.employee_id}"
                 for e in session.scalars(select(Employees))}
    defects = {d.defect_type_id: d.name or f"Тип №{d.defect_type_id}"
               for d in session.scalars(select(DefectType))}
    if blocked:
        st.warning("Маршрут на паузе: требуется осмотр или зарегистрирован брак.")
    if current:
        st.subheader(current.stage_name)
        if current.stage_name == curing_profile.OPERATION:
            for assignment in current.stage_equipment:
                profile = repo.assigned_profile(current, assignment)
                st.write("Профиль дозасветки:", profile["версия"] or "не подобран",
                         "·", profile["установка"] or "установка неизвестна",
                         "·", profile["материал"] or "материал неизвестен")
                if profile["версия"] and assignment.stage_requirements:
                    st.caption(profile["источник"])
                    for name, unit in curing_profile.PARAMETERS.items():
                        limits = [r for r in assignment.stage_requirements
                                  if r.time and (not current.start_time or r.time <= current.start_time)
                                  and r.equipment_parameter and r.equipment_parameter.name == name
                                  and r.equipment_parameter.unit and r.equipment_parameter.unit.designation == unit]
                        bounds = (f"{limits[0].min_value}–{limits[0].max_value}"
                                  if len(limits) == 1 else "нет однозначного диапазона")
                        st.write(f"{name} ({unit}): {bounds}")
        if not current.end_time:
            st.info("В истории пока нет события завершения этой стадии.")
        if st.button("Проиграть завершение стадии", disabled=blocked or not current.end_time):
            action(repo.advance, task_id, current.stage_id)
    elif not blocked:
        st.info("Все четыре стадии проиграны. Это не подтверждение ручной приёмки.")

    for check in reversed(checks):
        data = repo.details(check)
        if data["source"] == "profile":
            saved = data["profile"]
            st.caption(f"Дозасветка · назначение №{data['assignment']} · зафиксирован {saved['версия']} "
                       f"для {saved['установка']} / {saved['материал']}")
            continue
        origin = {"auto": "Автоматическая проверка", "manual": "Ручное наблюдение",
                  "repeat": "Повторный осмотр"}[data["source"]]
        active = data["state"] in (repo.OPEN, repo.TAKEN)
        with st.expander(f"{origin} №{check.check_id} · {check.stage.stage_name} · {data['state']}", expanded=active):
            if "evidence" in data:
                st.caption(f"Версия правила: {data['version']}")
                shown_profiles = []
                for row in data["evidence"]:
                    profile = row.get("профиль")
                    if profile and profile not in shown_profiles:
                        st.caption(f"Учебный профиль: {profile['версия'] or 'не подобран'} · "
                                   f"{profile['установка']} · {profile['материал']}")
                        shown_profiles.append(profile)
                    st.write(row.get("параметр", "Профиль стадии"), "—", row["статус"], "·", row["причина"])
                    if "факт" in row:
                        st.caption(f"Факт: {row['факт']} {row['единица']} · границы: {row['границы']}")
                    if row.get("возможные дефекты"):
                        st.write("Проверить при осмотре: " + ", ".join(row["возможные дефекты"].values()))
            if check.employee:
                st.write("Ответственный:", check.employee.full_name)
            if check.result:
                st.write("Результат:", RESULTS.get(check.result.name, check.result.name))
            if check.detected_defects:
                st.write("Обнаружено:", ", ".join(defects[d.defect_type_id] for d in check.detected_defects))
                advice = {link.defect_recomendation.name for defect in check.detected_defects
                          for link in defect.defect_type.defect_recomendation_links
                          if link.defect_recomendation and link.defect_recomendation.name}
                if advice:
                    st.write("Рекомендации из справочника:", "; ".join(sorted(advice)))
            if data.get("note"):
                st.write(data["note"])
            if data["state"] == repo.OPEN:
                assignee = st.selectbox("Исполнитель", employees, format_func=employees.get,
                                        index=None, key=f"worker-{check.check_id}")
                if st.button("Взять задание", disabled=assignee is None, key=f"take-{check.check_id}"):
                    action(repo.inspect, task_id, check.check_id, assignee, repo.TAKEN, [], "")
            if active:
                answer = form(f"inspection-{check.check_id}", employees, defects)
                if answer:
                    action(repo.inspect, task_id, check.check_id, *answer)

    visible = stages[:stages.index(current) + 1] if current else stages
    started = {s.stage_id: s.stage_name for s in visible if s.start_time}
    if started:
        st.subheader("Сообщить о замеченном дефекте")
        stage_id = st.selectbox("Стадия наблюдения", started, format_func=started.get)
        # A submitted form belongs to the stage and history version it was drawn for.
        key = f"manual-{task_id}-{stage_id}-{len(checks)}"
        token = st.session_state.setdefault(key + "-request", str(uuid4()))
        answer = form(key, employees, defects, manual=True)
        if answer:
            action(repo.report, task_id, stage_id, *answer, token)


def original_history(session):
    """Показывает исходные проверки без записей проигрывателя."""
    checks = session.scalars(select(QualityChecks).order_by(QualityChecks.check_date))
    rows = [{"Стадия": c.stage_id, "Дата": c.check_date,
             "Ответственный": c.employee.full_name if c.employee else None,
             "Комментарий": c.comment, "Результат": c.result.name if c.result else None}
            for c in checks if not (c.comment or "").startswith(repo.TAG)]
    st.dataframe(rows, hide_index=True)


try:
    with get_session() as reader:
        if st.radio("Режим", ("Проигрыватель", "Исходная история"), horizontal=True) == "Проигрыватель":
            replay(reader)
        else:
            original_history(reader)
except ValueError as exc:
    st.error(str(exc))
except SQLAlchemyError:
    st.error("Не удалось прочитать данные контроля качества. Проверьте подключение к базе.")
