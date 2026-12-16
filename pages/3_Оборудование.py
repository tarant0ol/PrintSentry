import streamlit as st
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from database import get_session
from models import Equipment, EquipmentModels, EquipmentParameters, StageEquipment, StageParameters

st.set_page_config(page_title="Оборудование", layout="wide")
st.title("Оборудование и производственные параметры")
st.caption("Синтетическая история из БД. Статус оборудования и измерения не обновляются с установок в реальном времени.")

with get_session() as session:
    machines = session.scalars(select(Equipment).options(
        joinedload(Equipment.equipment_model).joinedload(EquipmentModels.equipment_type)
    ).order_by(Equipment.equipment_id)).all()
    if not machines:
        st.info("В базе нет оборудования.")
        st.stop()

    inventory = {}
    labels = {}
    for machine in machines:
        model = machine.equipment_model
        kind = model.equipment_type if model else None
        inventory[machine.equipment_id] = {
            "ID": machine.equipment_id, "Тип": kind.name if kind else None,
            "Модель": model.name if model else None, "Серийный номер": machine.serial_number,
            "Статус в БД": machine.status, "Дата установки": machine.installation_date,
        }
        labels[machine.equipment_id] = f"№{machine.equipment_id} · {inventory[machine.equipment_id]['Модель'] or 'Без модели'} · {machine.serial_number or 'Без номера'}"
    st.dataframe(list(inventory.values()), hide_index=True)
    machine_id = st.selectbox("Экземпляр оборудования", list(labels), format_func=labels.get)
    machine = session.get(Equipment, machine_id)
    model = machine.equipment_model
    if model and model.description:
        st.write(model.description)

    parameters = {}
    if model and model.equipment_type_id is not None:
        catalog = session.scalars(select(EquipmentParameters).options(joinedload(EquipmentParameters.unit))
                                  .where(EquipmentParameters.equipment_type_id == model.equipment_type_id)
                                  .order_by(EquipmentParameters.name, EquipmentParameters.equipment_parameter_id))
        for param in catalog:
            parameters[param.equipment_parameter_id] = {
                "Параметр": param.name, "Единица": param.unit.designation if param.unit else None,
                "В справочнике типа": "Да", "Записей на экземпляре": 0,
            }

    assignments = session.scalars(select(StageEquipment).options(joinedload(StageEquipment.stage))
                                  .where(StageEquipment.equipment_id == machine_id)
                                  .order_by(StageEquipment.start_time.desc().nulls_last(),
                                            StageEquipment.stage_equipment_id.desc())).all()
    history = {}
    for assignment in assignments:
        stage = assignment.stage
        history[assignment.stage_equipment_id] = {
            "Назначение": assignment.stage_equipment_id, "Задание": stage.task_id if stage else None,
            "Стадия": stage.stage_name if stage else None, "Начало": assignment.start_time,
            "Завершение": assignment.end_time,
        }
    samples = session.scalars(select(StageParameters).options(
        joinedload(StageParameters.equipment_parameter).joinedload(EquipmentParameters.unit)
    ).where(StageParameters.stage_equipment_id.in_(history.keys()))
        .order_by(StageParameters.time.desc().nulls_last(), StageParameters.stage_parameter_id.desc()))
    facts = []
    for sample in samples:
        param = sample.equipment_parameter
        entry = parameters.setdefault(sample.equipment_parameter_id, {
            "Параметр": param.name if param else "Неизвестный параметр",
            "Единица": param.unit.designation if param and param.unit else None,
            "В справочнике типа": "Нет", "Записей на экземпляре": 0,
        })
        entry["Записей на экземпляре"] += 1
        context = history[sample.stage_equipment_id]
        facts.append({"Назначение": sample.stage_equipment_id, "Задание": context["Задание"],
                      "Стадия": context["Стадия"], "Параметр": entry["Параметр"],
                      "Значение": sample.value, "Единица": entry["Единица"], "Время измерения": sample.time})

    st.subheader("Параметры выбранного оборудования")
    if parameters:
        st.dataframe(list(parameters.values()), hide_index=True)
    else:
        st.info("Нет записей параметров ни в справочнике типа, ни в истории экземпляра.")
    st.subheader("История использования")
    if not history:
        st.info("Для этого экземпляра нет назначений на производственные стадии.")
        st.stop()
    st.dataframe(list(history.values()), hide_index=True)
    st.subheader("Журнал измерений")
    choices = {None: "Все назначения"}
    for assignment_id, row in history.items():
        choices[assignment_id] = f"№{assignment_id} · задание {row['Задание']} · {row['Стадия']}"
    selected = st.selectbox("Назначение оборудования", list(choices), format_func=choices.get)
    visible = [row for row in facts if selected is None or row["Назначение"] == selected]
    if visible:
        st.dataframe(visible, hide_index=True)
    else:
        st.info("В выбранной истории нет измерений. Соответствие требованиям не оценено.")
