"""Check that changing a unit in a protocol form converts the numbers that are in that unit."""

import sys
import unittest

import qt
import slicer

from openlifu.bf.focal_patterns import SinglePoint, Wheel
from openlifu.sim import SimSetup

from OpenLIFULib.class_definition_widgets import OpenLIFUAbstractDataclassDefinitionFormWidget


def edit_units(form, units_field, text):
    """Type a unit and leave the field, as a user would."""
    widget = form._field_widgets[units_field]
    widget.setText(text)
    widget.editingFinished.emit()
    slicer.app.processEvents()


def spinboxes(form, field):
    widget = form._field_widgets[field]
    if isinstance(widget, qt.QDoubleSpinBox):
        return [widget]
    layout = widget.layout()
    return [layout.itemAt(index).widget() for index in range(layout.count())]


class ProtocolConfigUnitsTest(unittest.TestCase):
    def setUp(self):
        module_widget = slicer.util.getModuleWidget("OpenLIFUProtocolConfig")
        self.module = sys.modules[type(module_widget).__module__]
        self.forms = []
        self.addCleanup(self._delete_forms)

    def _delete_forms(self):
        for form in self.forms:
            form.deleteLater()
        slicer.app.processEvents()

    def _form(self, factory, instance):
        form = factory()
        self.forms.append(form)
        form.update_form_from_class(instance)
        return form

    def _sim_setup_form(self, instance=None):
        return self._form(self.module.OpenLIFUSimSetupDefinitionFormWidget, instance or SimSetup())

    def test_changing_spatial_units_converts_extents_and_spacing(self):
        form = self._sim_setup_form()
        edit_units(form, "units", "cm")
        result = form.get_form_as_class()
        self.assertEqual("cm", result.units)
        self.assertAlmostEqual(0.1, result.spacing)
        for actual, expected in zip(
            (*result.x_extent, *result.y_extent, *result.z_extent), (-3, 3, -3, 3, -0.4, 6),
        ):
            self.assertAlmostEqual(expected, actual)

    def test_limits_follow_the_unit(self):
        form = self._sim_setup_form()
        z_minimum = spinboxes(form, "z_extent")[0]
        x_maximum = spinboxes(form, "x_extent")[1]
        edit_units(form, "units", "cm")
        self.assertAlmostEqual(-0.4, z_minimum.minimum)
        self.assertAlmostEqual(-0.4, z_minimum.maximum)
        self.assertAlmostEqual(20, x_maximum.maximum)
        edit_units(form, "units", "mm")
        self.assertAlmostEqual(-4, z_minimum.value)
        self.assertAlmostEqual(200, x_maximum.maximum)
        self.assertAlmostEqual(30, x_maximum.value)

    def test_loading_a_setup_in_other_units_keeps_its_numbers(self):
        saved = SimSetup(units="cm", spacing=0.1, x_extent=(-3., 3.), y_extent=(-3., 3.), z_extent=(-0.4, 6.))
        form = self._sim_setup_form(saved)
        result = form.get_form_as_class()
        self.assertEqual("cm", result.units)
        self.assertAlmostEqual(-0.4, result.z_extent[0])
        self.assertAlmostEqual(6, result.z_extent[1])
        self.assertAlmostEqual(0.1, result.spacing)
        # A later setup in the default unit must not be limited by the previous one.
        form.update_form_from_class(SimSetup())
        self.assertAlmostEqual(-4, form.get_form_as_class().z_extent[0])
        self.assertAlmostEqual(60, form.get_form_as_class().z_extent[1])

    def test_an_invalid_or_unrelated_unit_does_not_change_the_numbers(self):
        form = self._sim_setup_form()
        for text in ("", "s", "kPa", "not a unit"):
            with self.subTest(text=text):
                edit_units(form, "units", text)
                self.assertAlmostEqual(30, spinboxes(form, "x_extent")[1].value)
                self.assertAlmostEqual(-4, spinboxes(form, "z_extent")[0].value)
        # Correcting the unit afterwards still converts from the last valid one.
        edit_units(form, "units", "cm")
        self.assertAlmostEqual(3, spinboxes(form, "x_extent")[1].value)

    def test_changing_pressure_units_converts_the_target_pressure(self):
        for cls in (SinglePoint, Wheel):
            with self.subTest(cls=cls.__name__):
                form = self._form(
                    lambda: OpenLIFUAbstractDataclassDefinitionFormWidget(cls, None, False),
                    cls(target_pressure=100000.0, units="Pa"),
                )
                edit_units(form, "units", "kPa")
                result = form.get_form_as_class()
                self.assertEqual("kPa", result.units)
                self.assertAlmostEqual(100, result.target_pressure)
                edit_units(form, "units", "MPa")
                self.assertAlmostEqual(0.1, form.get_form_as_class().target_pressure)

    def test_changing_wheel_distance_units_converts_only_the_radius(self):
        form = self._form(
            lambda: OpenLIFUAbstractDataclassDefinitionFormWidget(Wheel, None, False),
            Wheel(target_pressure=100000.0, units="Pa", spoke_radius=5.0, distance_units="mm"),
        )
        edit_units(form, "distance_units", "cm")
        result = form.get_form_as_class()
        self.assertAlmostEqual(0.5, result.spoke_radius)
        self.assertAlmostEqual(100000, result.target_pressure)
