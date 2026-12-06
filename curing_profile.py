"""Учебный профиль контроля, не пресет управления установкой."""

OPERATION = "УФ-отверждение"
VERSION = "demo-cure-c2-v1"
MATERIALS = {
    ("Synthetic Materials Lab", "Standard Resin Grey"),
    ("Advanced Polymer Lab", "Tough Resin Black"),
    ("Optical Materials Lab", "Transparent Resin"),
}
PARAMETERS = {
    "UV curing duration": "min",
    "Curing temperature": "°C",
    "UV intensity": "W/cm2",
}


def describe(stage, assignment):
    """Подбирает учебный профиль дозасветки по установке и материалу; при несовпадении версия равна None."""
    equipment = assignment.equipment
    model = equipment.equipment_model if equipment else None
    batch = stage.task.material_batch
    material = batch.material if batch else None
    applicable = bool(model and model.name == "CureStation C2" and material
                      and (material.manufacturer, material.name) in MATERIALS)
    return {
        "версия": VERSION if applicable else None,
        "установка": model.name if model else None,
        "материал": material.name if material else None,
        "производитель материала": material.manufacturer if material else None,
        "источник": "Синтетические требования к назначению оборудования на начало стадии",
    }
