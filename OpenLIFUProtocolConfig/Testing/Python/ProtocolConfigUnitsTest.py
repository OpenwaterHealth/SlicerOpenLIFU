"""Check that changing a unit in a protocol form converts the numbers that are in that unit."""

import sys
import unittest

import qt
import slicer

from openlifu.bf.apod_methods import MaxAngle, PiecewiseLinear
from openlifu.bf.focal_patterns import SinglePoint, Wheel
from openlifu.plan import SolutionAnalysisOptions
from openlifu.seg.virtual_fit import VirtualFitOptions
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

    def test_unit_spelling_in_another_case_is_the_same_unit(self):
        form = self._form(
            lambda: OpenLIFUAbstractDataclassDefinitionFormWidget(SinglePoint, None, False),
            SinglePoint(target_pressure=1.0, units="MPa"),
        )
        edit_units(form, "units", "pa")
        self.assertAlmostEqual(1e6, spinboxes(form, "target_pressure")[0].value)
        edit_units(form, "units", "kpa")
        self.assertAlmostEqual(1e3, spinboxes(form, "target_pressure")[0].value)
        edit_units(form, "units", "Pa")
        self.assertAlmostEqual(1e6, form.get_form_as_class().target_pressure)

    def test_changing_virtual_fit_units_converts_lengths_but_not_angles(self):
        form = self._form(
            lambda: OpenLIFUAbstractDataclassDefinitionFormWidget(VirtualFitOptions, None, False),
            VirtualFitOptions(),
        )
        edit_units(form, "units", "cm")
        result = form.get_form_as_class()
        self.assertEqual("cm", result.units)
        self.assertAlmostEqual(5, result.transducer_steering_center_distance)
        for limits in result.steering_limits:
            self.assertAlmostEqual(-5, limits[0])
            self.assertAlmostEqual(5, limits[1])
        self.assertAlmostEqual(1.5, result.planefit_dyaw_extent)
        self.assertAlmostEqual(0.3, result.planefit_dyaw_step)
        self.assertAlmostEqual(1.5, result.planefit_dpitch_extent)
        self.assertAlmostEqual(0.3, result.planefit_dpitch_step)
        self.assertEqual((-10, 150), tuple(result.pitch_range))
        self.assertEqual((-65, 65), tuple(result.yaw_range))
        self.assertAlmostEqual(5, result.pitch_step)
        self.assertAlmostEqual(5, result.yaw_step)
        self.assertEqual(4, result.top_n_candidates)
        edit_units(form, "units", "mm")
        self.assertAlmostEqual(50, form.get_form_as_class().transducer_steering_center_distance)

    def test_changing_analysis_distance_units_converts_the_radii(self):
        form = self._form(self.module.OpenLIFUSolutionAnalysisOptionsDefinitionFormWidget, SolutionAnalysisOptions())
        edit_units(form, "distance_units", "mm")
        result = form.get_form_as_class()
        self.assertEqual("mm", result.distance_units)
        self.assertAlmostEqual(2.5, result.mainlobe_radius)
        self.assertAlmostEqual(5, result.beamwidth_radius)
        self.assertAlmostEqual(3, result.sidelobe_radius)
        self.assertAlmostEqual(1, result.sidelobe_zmin)
        self.assertAlmostEqual(1500, result.standoff_sound_speed)
        self.assertAlmostEqual(1000, result.ref_density)
        self.assertEqual((1., 1., 5.), tuple(result.mainlobe_aspect_ratio))
        edit_units(form, "distance_units", "m")
        self.assertAlmostEqual(2.5e-3, form.get_form_as_class().mainlobe_radius)

    def test_changing_angle_units_converts_the_apodization_angles(self):
        form = self._form(
            lambda: OpenLIFUAbstractDataclassDefinitionFormWidget(MaxAngle, None, False), MaxAngle(max_angle=90.0),
        )
        edit_units(form, "units", "rad")
        self.assertAlmostEqual(1.5707963, form.get_form_as_class().max_angle, places=6)
        form = self._form(
            lambda: OpenLIFUAbstractDataclassDefinitionFormWidget(PiecewiseLinear, None, False),
            PiecewiseLinear(zero_angle=90.0, rolloff_angle=45.0),
        )
        edit_units(form, "units", "rad")
        result = form.get_form_as_class()
        self.assertAlmostEqual(1.5707963, result.zero_angle, places=6)
        self.assertAlmostEqual(0.7853982, result.rolloff_angle, places=6)
        edit_units(form, "units", "deg")
        self.assertAlmostEqual(45, form.get_form_as_class().rolloff_angle, places=5)
