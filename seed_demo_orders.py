"""Добавление одноэкземплярных сценариев из синтетической истории PrintSentry."""
from datetime import datetime

from sqlalchemy import select, text

from database import get_session
from models import (OrderProducts, Orders, ProductionStages, ProductionTasks,
                    StageEquipment, StageParameters, StageRequirements)
from quality_repository import STAGES, route


SCENARIOS = (
    (1, "Без отклонений"),
    (6, "Отклонение при печати"),
    (3, "Отклонения при печати и промывке"),
    (5, "Отклонения при печати, промывке и дозасветке"),
)


def add_demo_orders(session):
    """Копирует только исходные данные стадий; повторный запуск сохраняет уже начатые прогоны."""
    session.execute(text("SELECT pg_advisory_xact_lock(748309162)"))
    created = []
    for day, (template_id, title) in enumerate(SCENARIOS, start=1):
        label = f"[PrintSentry:demo-orders:v1:{template_id}] {title}"
        existing = session.scalar(select(Orders.order_id).where(Orders.comment == label))
        if existing is not None:
            continue
        template = session.get(ProductionTasks, template_id)
        if not template or not template.start_time or not template.end_time:
            raise ValueError(f"Нет завершённого задания-образца №{template_id}")
        offset = datetime(2026, 12, day, 9) - template.start_time

        def shifted(value):
            """Переносит время в учебный маршрут, сохраняя интервалы и пропуски."""
            return value + offset if value is not None else None

        item = template.order_product
        order = Orders(comment=label, created_at=shifted(template.start_time),
                       total_cost=item.unit_price, status="Контроль качества")
        position = OrderProducts(order=order, product_id=item.product_id, quantity=1, unit_price=item.unit_price)
        task = ProductionTasks(order_product=position, material_batch_id=template.material_batch_id,
                               start_time=shifted(template.start_time), end_time=shifted(template.end_time),
                               status=template.status)
        session.add(task)
        for stage in template.production_stages:
            if not stage.start_time or not stage.end_time or not stage.stage_equipment:
                raise ValueError(f"Неполная стадия №{stage.stage_id}")
            copy = ProductionStages(task=task, stage_name=stage.stage_name, status=stage.status,
                                    start_time=shifted(stage.start_time), end_time=shifted(stage.end_time))
            session.add(copy)
            for source in stage.stage_equipment:
                equipment = StageEquipment(stage=copy, equipment_id=source.equipment_id,
                                           start_time=shifted(source.start_time), end_time=shifted(source.end_time))
                session.add(equipment)
                for limit in source.stage_requirements:
                    equipment.stage_requirements.append(StageRequirements(
                        equipment_parameter_id=limit.equipment_parameter_id, min_value=limit.min_value,
                        max_value=limit.max_value, time=shifted(limit.time)))
                for sample in source.stage_parameters:
                    equipment.stage_parameters.append(StageParameters(
                        equipment_parameter_id=sample.equipment_parameter_id, value=sample.value,
                        time=shifted(sample.time)))
        session.flush()
        stages, checks, current, blocked = route(session, task.task_id)
        if checks or blocked or current != stages[0] or len(stages) != len(STAGES):
            raise ValueError("Новый маршрут не готов к первому шагу")
        created.append((order.order_id, task.task_id, title))
    return created


if __name__ == "__main__":
    with get_session() as session, session.begin():
        result = add_demo_orders(session)
    print("Добавлены (заказ, задание, сценарий):", result)
