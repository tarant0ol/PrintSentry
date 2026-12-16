"""Учебный профиль контроля, не пресет управления установкой."""

OPERATION = "УФ-отверждение"
VERSION = "demo-cure-c2-v2"
MATERIALS = {
    ("Synthetic Materials Lab", "Standard Resin Grey"),
    ("Advanced Polymer Lab", "Tough Resin Black"),
    ("Optical Materials Lab", "Transparent Resin"),
}
# Синтетический рецепт из учебного набора, не регламент производителя.
LIMITS = {
    "UV curing duration": ("min", 5, 15),
    "Curing temperature": ("°C", 25, 40),
    "UV intensity": ("W/cm2", 2, 5),
}
PARAMETERS = {name: unit for name, (unit, _, _) in LIMITS.items()}


def describe(stage, assignment):
    """Подбирает учебный профиль дозасветки по установке и материалу; при несовпадении версия равна None."""
    equipment = assignment.equipment
    model = equipment.equipment_model if equipment else None
    batch = stage.task.material_batch
    material = batch.material if batch else None
    applicable = bool(stage.stage_name == OPERATION and model and model.name == "CureStation C2" and material
                      and (material.manufacturer, material.name) in MATERIALS)
    return {
        "версия": VERSION if applicable else None,
        "установка": model.name if model else None,
        "материал": material.name if material else None,
        "производитель материала": material.manufacturer if material else None,
        "источник": "Каталог учебных диапазонов PrintSentry",
        "диапазоны": dict(LIMITS) if applicable else {},
    }
