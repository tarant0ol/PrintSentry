import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool
from streamlit.testing.v1 import AppTest

import quality_repository as repo
import curing_profile
from models import (
    Base, DefectParameters, DefectType, Employees, EquipmentParameters, OrderProducts,
    ProductionStages, ProductionTasks, QualityResults, StageEquipment, StageParameters,
    StageRequirements, Units, Equipment, EquipmentModels, EquipmentType, Materials, MaterialBatches,
)
from quality_engine import compare, DEVIATION, OK, UNKNOWN


class Rules(unittest.TestCase):
    def test_inclusive_and_missing(self):
        """Проверяет включительные границы и обработку непригодных данных."""
        for value, expected in [("2", OK), ("4", OK), ("1.99", DEVIATION), ("4.01", DEVIATION),
                                (None, UNKNOWN), ("NaN", UNKNOWN), ("abc", UNKNOWN)]:
            with self.subTest(value=value):
                self.assertEqual(compare(value, [(2, 4)], "s")[0], expected)
        for ranges, unit in [([], "s"), ([(4, 2)], "s"), ([(2, 4)], None), ([(2, 4), (2, 5)], "s")]:
            self.assertEqual(compare(3, ranges, unit)[0], UNKNOWN)


class Workflow(unittest.TestCase):
    def setUp(self):
        """Создаёт изолированное учебное задание в базе теста."""
        engine = create_engine("sqlite://", poolclass=StaticPool,
                               connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)
        self.s = Session(engine)
        self.addCleanup(self.s.close)
        self.now = datetime(2026, 1, 1)
        task = ProductionTasks(order_product=OrderProducts(quantity=1))
        self.stages = [ProductionStages(stage_name=name, start_time=self.now, end_time=self.now,
                                        task=task) for name in repo.STAGES]
        self.defect = DefectType(name="Тестовый дефект")
        param = EquipmentParameters(name="Тест", unit=Units(designation="s"))
        param.defect_parameters.append(DefectParameters(defect_type=self.defect))
        self.assignment = StageEquipment(stage=self.stages[0])
        self.assignment.stage_requirements.append(StageRequirements(
            equipment_parameter=param, min_value=2, max_value=4, time=self.now))
        self.assignment.stage_parameters.append(StageParameters(
            equipment_parameter=param, value="5", time=self.now))
        self.s.add_all([task, Employees(employee_id=1), self.assignment])
        self.s.add_all(QualityResults(name=name) for name in repo.OUTCOMES)
        self.s.commit()
        self.task = task.task_id
        self.stage = self.stages[0].stage_id

    def test_curing_profile_applies_only_to_matching_context(self):
        """Проверяет применимость профиля, полноту параметров, единицы и время требований."""
        stage = self.stages[-1]
        stage.end_time = self.now + timedelta(hours=1)
        material = Materials(name="Standard Resin Grey", manufacturer="Synthetic Materials Lab")
        stage.task.material_batch = MaterialBatches(material=material)
        assignment = StageEquipment(stage=stage, equipment=Equipment(
            equipment_model=EquipmentModels(name="CureStation C2")))
        self.s.add(assignment)
        for name, unit in curing_profile.PARAMETERS.items():
            parameter = EquipmentParameters(name=name, unit=Units(designation=unit))
            assignment.stage_requirements.append(StageRequirements(
                equipment_parameter=parameter, min_value=1, max_value=2, time=self.now))
            assignment.stage_parameters.append(StageParameters(
                equipment_parameter=parameter, value="2", time=stage.end_time))
        self.s.flush()
        self.assertEqual([r["статус"] for r in repo.assess(stage)], [OK] * 3)
        assignment.stage_requirements[0].time = stage.end_time
        assignment.stage_parameters[1].equipment_parameter.unit.designation = "unknown"
        assignment.stage_requirements.pop()
        assignment.stage_parameters.pop()
        self.assertEqual([r["статус"] for r in repo.assess(stage)], [UNKNOWN] * 3)
        material.name = "Другая смола"
        rows = repo.assess(stage)
        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0]["профиль"]["версия"])
        self.assertEqual(rows[0]["статус"], UNKNOWN)

    def test_prepare_curing_from_catalog(self):
        """Для новой стадии фиксирует только полный профиль, без дублей и подмены истории."""
        stage = self.stages[-1]
        stage.start_time = stage.end_time = None
        kind = EquipmentType(name="Учебная камера")
        model = EquipmentModels(name="CureStation C2", equipment_type=kind)
        assignment = StageEquipment(stage=stage, equipment=Equipment(equipment_model=model))
        self.s.add(assignment)
        material = Materials(name="Другая смола", manufacturer="Synthetic Materials Lab")
        stage.task.material_batch = MaterialBatches(material=material)
        self.s.flush()
        args = (self.s, self.task, assignment.stage_equipment_id)
        with self.assertRaises(ValueError):
            repo.prepare_curing(*args)
        material.name = "Standard Resin Grey"
        for name, unit in curing_profile.PARAMETERS.items():
            self.s.add(EquipmentParameters(name=name, unit=Units(designation=unit), equipment_type=kind))
        legacy = StageRequirements(min_value=100, max_value=200)
        assignment.stage_requirements.append(legacy)
        with self.assertRaises(ValueError):
            repo.prepare_curing(*args)
        self.assertEqual(assignment.stage_requirements, [legacy])
        assignment.stage_requirements.remove(legacy)
        repo.prepare_curing(*args)
        self.s.commit()
        repo.prepare_curing(*args)
        self.assertEqual(len(repo.history(self.s, self.task)), 1)
        saved = repo.assigned_profile(stage, assignment)
        self.assertEqual(saved["версия"], curing_profile.VERSION)
        rows = assignment.stage_requirements
        self.assertEqual({r.equipment_parameter.name: (r.min_value, r.max_value) for r in rows},
                         {name: (low, high) for name, (_, low, high) in curing_profile.LIMITS.items()})
        stage.start_time = rows[0].time + timedelta(minutes=1)
        stage.end_time = stage.start_time + timedelta(minutes=15)
        for r in rows:
            assignment.stage_parameters.append(StageParameters(equipment_parameter=r.equipment_parameter,
                value=str(r.min_value), time=stage.end_time))
        self.s.flush()
        self.assertEqual([r["статус"] for r in repo.assess(stage)], [OK] * 3)

    def test_deviation_refusal_and_retry(self):
        """Проверяет паузу, явный отказ и защиту от повторного события."""
        repo.advance(self.s, self.task, self.stage)
        repo.advance(self.s, self.task, self.stage)
        _, checks, current, blocked = repo.route(self.s, self.task)
        self.assertTrue(blocked)
        self.assertEqual(len(checks), 1)
        check = checks[0]
        self.assertEqual(len(check.stage_risk_assessments[0].predicted_defects), 1)
        repo.inspect(self.s, self.task, check.check_id, 1, repo.TAKEN, [], "")
        with self.assertRaises(ValueError):
            repo.advance(self.s, self.task, current.stage_id)
        with self.assertRaises(ValueError):
            repo.inspect(self.s, self.task, check.check_id, 1, repo.DECLINED, [], "")
        repo.inspect(self.s, self.task, check.check_id, 1, repo.DECLINED, [], "Причина")
        self.s.commit()
        self.assertFalse(repo.route(self.s, self.task)[3])
        self.assertIsNone(check.result_id)
        self.assertEqual(repo.details(check)["evidence"][0]["статус"], DEVIATION)

    def test_manual_during_print_and_after_completion(self):
        """Проверяет ручную регистрацию во время изготовления и после последней стадии."""
        self.stages[0].end_time = None
        defect_ids = [self.defect.defect_type_id]
        with self.assertRaises(ValueError):
            repo.advance(self.s, self.task, self.stage)
        for _ in range(2):
            repo.report(self.s, self.task, self.stage, 1, "Passed with remarks", defect_ids, "Осмотр", "token")
        self.assertEqual(len(repo.history(self.s, self.task)), 1)
        self.stages[0].end_time = self.now
        for stage in self.stages:
            repo.advance(self.s, self.task, stage.stage_id)
            check = repo.history(self.s, self.task)[-1]
            repo.inspect(self.s, self.task, check.check_id, 1, "Passed", [], "")
        repo.report(self.s, self.task, self.stages[-1].stage_id, 1, "Failed", defect_ids, "Осмотр", "new")
        self.s.commit()
        _, checks, current, blocked = repo.route(self.s, self.task)
        self.assertTrue(blocked)
        self.assertIsNone(current)
        self.assertEqual(len(checks[-1].detected_defects), 1)

    def test_mixed_and_future_measurements(self):
        """Проверяет смешанные основания, исключение будущих измерений и ограничение количества."""
        param = EquipmentParameters(name="Второй", unit=Units(designation="s"))
        self.assignment.stage_requirements.append(StageRequirements(
            equipment_parameter=param, min_value=0, max_value=1, time=self.now))
        self.assignment.stage_parameters.append(StageParameters(
            equipment_parameter=param, value="0", time=self.now + timedelta(seconds=1)))
        self.s.flush()
        self.assertCountEqual([row["статус"] for row in repo.assess(self.stages[0])], [DEVIATION, UNKNOWN])
        self.assignment.stage.task.order_product.quantity = 2
        with self.assertRaises(ValueError):
            repo.advance(self.s, self.task, self.stage)

    def test_operator_page(self):
        """Проходит в Streamlit сценарий отказа и ручной регистрации дефекта."""
        page = next((Path(__file__).parent / "pages").glob("2_*.py"))
        with patch("database.get_session", sessionmaker(self.s.get_bind())):
            app = AppTest.from_file(str(page), default_timeout=15).run()
            app.button[0].click().run()
            self.assertFalse(list(app.exception))
            self.assertTrue(app.button[0].disabled)
            app.selectbox[2].select(1)
            app.selectbox[3].select(repo.DECLINED)
            app.text_area[0].input("Тестовая причина")
            app.button[2].click().run()
            self.assertFalse(list(app.error))
            self.assertFalse(app.button[0].disabled)
            app.selectbox[-2].select(1)
            app.multiselect[-1].select(self.defect.defect_type_id)
            app.selectbox[-1].select("Failed")
            app.text_area[-1].input("Осмотр во время промывки")
            app.button[-1].click().run()
            self.assertFalse(list(app.exception))
            self.assertFalse(list(app.error))
            self.assertTrue(app.button[0].disabled)


if __name__ == "__main__":
    unittest.main()
