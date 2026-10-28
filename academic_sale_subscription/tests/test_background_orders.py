##############################################################################
# For copyright and license notices, see __manifest__.py file in module root
# directory
##############################################################################
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import UserError
from odoo.tests.common import TransactionCase, new_test_user, tagged
from odoo.tools import mute_logger
from psycopg2.errors import SerializationFailure


@tagged("post_install", "-at_install")
class TestBackgroundOrders(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Partner = cls.env["res.partner"]
        cls.company = cls.env.company
        cls.user = new_test_user(
            cls.env,
            login="test_batch_manager",
            groups="academic.group_manager,sales_team.group_sale_manager",
            company_id=cls.company.id,
        )

        cls.level_1 = cls.env["academic.level"].create({"name": "Test Batch Level 1"})
        cls.level_2 = cls.env["academic.level"].create({"name": "Test Batch Level 2"})
        cls.section = cls.env["academic.section"].create(
            {
                "name": "Test Batch Plan",
                "level_line_ids": [
                    Command.create({"level_id": cls.level_1.id, "sequence": 10}),
                    Command.create({"level_id": cls.level_2.id, "sequence": 20}),
                ],
            }
        )
        cls.company.section_ids = [Command.link(cls.section.id)]

        relationship = cls.env["res.partner.relationship"].create({"name": "Test Batch Parent"})
        paying_role = cls.env.ref("academic.paying_role")
        family = Partner.create({"name": "Test Batch Family", "partner_type": "family"})
        payer = Partner.create({"name": "Test Batch Payer", "partner_type": "parent"})
        cls.students = Partner.create(
            [{"name": f"Test Batch Student {i}", "partner_type": "student", "parent_id": family.id} for i in range(4)]
        )
        cls.env["res.partner.link"].create(
            [
                {
                    "student_id": student.id,
                    "partner_id": payer.id,
                    "relationship_id": relationship.id,
                    "role_ids": [Command.set(paying_role.ids)],
                }
                for student in cls.students
            ]
        )

        cls.plan = cls.env["sale.subscription.plan"].create(
            {"name": "Test Batch Monthly", "billing_period_value": 1, "billing_period_unit": "month"}
        )
        cls.product = cls.env["product.product"].create(
            {
                "name": "Test Batch Registration",
                "type": "service",
                "recurring_invoice": True,
                "academic_product_type": "registration",
                "list_price": 100.0,
            }
        )
        cls.template = cls.env["sale.order.template"].create(
            {
                "name": "Test Batch Template",
                "plan_id": cls.plan.id,
                "sale_order_template_line_ids": [Command.create({"product_id": cls.product.id})],
            }
        )

    def setUp(self):
        super().setUp()
        # only the jobs of the test: the runner below would also pick the ones left in the database
        self.env["bg.job"].search([("state", "in", ["enqueued", "waiting"])]).state = "canceled"

    def _set_threshold(self, value):
        self.env["ir.config_parameter"].sudo().set_str("academic_sale_subscription.background_order_threshold", value)

    def _group(self, students):
        return self.env["academic.group"].create(
            {
                "year": 2026,
                "company_id": self.company.id,
                "section_id": self.section.id,
                "level_id": self.level_1.id,
                "manage_sale_workflow": True,
                "capacity": 10,
                "student_ids": [Command.set(students.ids)],
            }
        )

    def _reenroll(self, group, status_sale="confirmed"):
        wizard = (
            self.env["academic.reenrollment.wizard"]
            .with_user(self.user)
            .with_context(active_ids=group.ids)
            .create(
                {
                    "template_id": self.template.id,
                    "next_invoice_date": "2027-03-01",
                    "validity_date": "2027-02-01",
                    "status_sale": status_sale,
                }
            )
        )
        return wizard.action_reenroll()

    def _orders(self, students):
        return self.env["sale.order"].search([("partner_id", "in", students.ids)])

    def _jobs(self):
        return self.env["bg.job"].search(
            [("method", "=", "_create_academic_orders"), ("create_uid", "=", self.user.id)]
        )

    def _run_jobs(self):
        """Run the queued jobs as the base_bg runner would, returning the messages sent."""
        Job = self.env["bg.job"]
        # base_bg commits around each job, which a test cursor refuses
        with patch.object(self.env.cr, "commit"), patch.object(type(Job), "_notify_user") as notify:
            while job := Job.search([("method", "=", "_create_academic_orders"), ("state", "=", "enqueued")], limit=1):
                job.state = "running"
                job.run()
        return [call.args[0] for call in notify.call_args_list]

    def test_01_under_the_threshold_orders_are_created_right_away(self):
        self._set_threshold(10)
        self._reenroll(self._group(self.students))

        self.assertFalse(self._jobs(), "few students must keep the immediate flow")
        orders = self._orders(self.students)
        self.assertEqual(len(orders), 4)
        self.assertEqual(set(orders.mapped("state")), {"sale"})

    def test_02_over_the_threshold_orders_go_to_a_background_job(self):
        self._set_threshold(2)
        self._reenroll(self._group(self.students))

        jobs = self._jobs()
        self.assertEqual(len(jobs), 2, "4 students in jobs of 2")
        self.assertEqual(jobs.create_uid, self.user, "base_bg runs the jobs as who queued them")
        self.assertFalse(self._orders(self.students), "no order may be created within the request")
        target = self.env["academic.group"].search([("year", "=", 2027), ("section_id", "=", self.section.id)])
        self.assertEqual(target.level_id, self.level_2, "the next year group is created right away")

        messages = self._run_jobs()

        orders = self._orders(self.students)
        self.assertEqual(len(orders), 4)
        self.assertEqual(set(orders.mapped("state")), {"sale"})
        self.assertEqual(orders.order_line.group_id, target)
        self.assertEqual(orders.user_id, self.user, "the orders belong to who ran the wizard, not to the cron")
        self.assertEqual(orders.create_uid, self.user)
        self.assertEqual(len(messages), 2, "one message per job")
        self.assertIn("2 academic order(s) created", messages[0])

    def test_03_queued_students_are_not_proposed_again(self):
        """Between the queueing and the job run, a second wizard must not duplicate them."""
        self._set_threshold(2)
        group = self._group(self.students)
        self._reenroll(group)

        second = (
            self.env["academic.reenrollment.wizard"].with_user(self.user).with_context(active_ids=group.ids).create({})
        )
        self.assertFalse(second.line_ids.student_ids)
        self.assertEqual(sorted(second.line_ids.excluded_enrolled_ids.ids), sorted(self.students.ids))

    @mute_logger("odoo.sql_db", "odoo.addons.academic_sale_subscription.models.res_partner")
    def test_04_a_failing_student_does_not_stop_the_rest(self):
        self._set_threshold(2)
        broken = self.env["res.partner"].create(
            {
                "name": "Test Background Broken Student",
                "partner_type": "student",
                "parent_id": self.students[0].parent_id.id,
            }
        )
        self.env["res.partner.link"].create(
            {
                "student_id": broken.id,
                "partner_id": self.students[0].student_link_ids.partner_id.id,
                "relationship_id": self.students[0].student_link_ids.relationship_id.id,
                "role_ids": [Command.set(self.env.ref("academic.paying_role").ids)],
            }
        )
        self._reenroll(self._group(self.students | broken), status_sale="draft")

        SaleOrder = type(self.env["sale.order"])
        create = SaleOrder.create

        def create_failing_for_broken(model, vals_list):
            if any(
                vals.get("partner_id") == broken.id
                for vals in ([vals_list] if isinstance(vals_list, dict) else vals_list)
            ):
                raise UserError("Test Background order refused")
            return create(model, vals_list)

        with patch.object(SaleOrder, "create", create_failing_for_broken):
            messages = self._run_jobs()

        self.assertFalse(self._orders(broken))
        self.assertEqual(len(self._orders(self.students)), 4)
        self.assertEqual(set(self._jobs().mapped("state")), {"done"}, "the failure must not cancel the next job")
        summary = next(m for m in messages if broken.name in m)
        self.assertIn("academic order(s) created", summary)

    def test_05_mass_order_wizard_also_goes_to_the_background(self):
        self._set_threshold(2)
        group = self._group(self.students)
        wizard = (
            self.env["academic.order.wizard"]
            .with_user(self.user)
            .with_context(active_ids=self.students.ids)
            .create({"template_id": self.template.id, "next_invoice_date": "2027-03-01", "validity_date": "2027-02-01"})
        )
        # opened from the students, not from a group: the group is set on the line
        wizard.order_wizard_line_ids.academic_group_id = group
        wizard.action_create_mass_subscription()

        self.assertFalse(self._orders(self.students))
        self.assertEqual(group._get_pending_registration_students(), self.students)
        self._run_jobs()
        orders = self._orders(self.students)
        self.assertEqual(len(orders), 4)
        self.assertEqual(orders.plan_id, self.plan)
        self.assertEqual(set(orders.mapped("state")), {"draft"})

    def test_06_a_group_is_readable_without_access_to_jobs(self):
        reader = new_test_user(self.env, login="test_bg_reader", groups="base.group_user")
        self._set_threshold(2)
        group = self._group(self.students)
        self._reenroll(group)
        target = self.env["academic.group"].search([("year", "=", 2027), ("section_id", "=", self.section.id)])
        self.assertEqual(target.with_user(reader).registration_student_count, 4)

    @mute_logger("odoo.addons.base.models.ir_config_parameter")
    def test_07_the_threshold_defaults_to_fifty(self):
        Wizard = self.env["academic.order.wizard"]
        self.env["ir.config_parameter"].sudo().search(
            [("key", "=", "academic_sale_subscription.background_order_threshold")]
        ).unlink()
        self.assertEqual(Wizard._get_background_threshold(), 50, "without the parameter")
        self._set_threshold("fifty")
        self.assertEqual(Wizard._get_background_threshold(), 50, "with a wrong value")

    def test_08_one_batch_for_the_whole_run(self):
        """Two source groups in the same run share one batch, instead of one batch per group."""
        self._set_threshold(2)
        first, second = self._group(self.students[:2]), self._group(self.students[2:])
        wizard = (
            self.env["academic.reenrollment.wizard"]
            .with_user(self.user)
            .with_context(active_ids=(first | second).ids)
            .create(
                {
                    "template_id": self.template.id,
                    "next_invoice_date": "2027-03-01",
                    "validity_date": "2027-02-01",
                    "status_sale": "draft",
                }
            )
        )
        wizard.action_reenroll()

        jobs = self._jobs()
        self.assertEqual(len(jobs), 2, "4 students in jobs of 2")
        self.assertEqual(len(set(jobs.mapped("batch_key"))), 1)
        self._run_jobs()
        self.assertEqual(len(self._orders(self.students)), 4)

    def test_09_only_waiting_jobs_of_the_group_count(self):
        self._set_threshold(2)
        self._reenroll(self._group(self.students))
        target = self.env["academic.group"].search([("year", "=", 2027), ("section_id", "=", self.section.id)])
        other = self._group(self.env["res.partner"])

        self.assertEqual(target._get_pending_registration_students(), self.students)
        self.assertFalse(other._get_pending_registration_students(), "a job of another group must not count")
        for state in ("failed", "done", "canceled"):
            self._jobs().state = state
            self.assertFalse(target._get_pending_registration_students(), f"a {state} job must not count")

    def test_10_a_job_without_its_orders_fails_the_duplicate_check(self):
        """If the job arguments change shape, the check fails instead of letting orders be duplicated."""
        group = self._group(self.students)
        self.env["base.bg"].bg_enqueue_records(self.students, "_create_academic_orders", order_vals={})
        with self.assertRaises(KeyError):
            group._get_queued_registration_students()

    def test_11_database_contention_reaches_base_bg(self):
        """A transient error must stop the job so base_bg retries it, not count as a failed student."""
        entry = {"order_vals": {}, "student_ids": self.students.ids, "group_ids": []}
        with (
            patch.object(type(self.env["sale.order"]), "create", side_effect=SerializationFailure()),
            self.assertRaises(SerializationFailure),
        ):
            self.students._create_academic_orders([entry])

    def test_12_only_dates_are_converted_for_the_job(self):
        wizard = self.env["academic.order.wizard"].create(
            {
                "student_ids": [Command.set(self.students.ids)],
                "template_id": self.template.id,
                "next_invoice_date": "2027-03-01",
                "validity_date": "2027-02-01",
            }
        )
        order_vals = wizard._prepare_background_order()["order_vals"]
        self.assertEqual(order_vals["validity_date"], "2027-02-01")
        self.assertEqual(order_vals["start_date"], "2027-03-01")

        entry = {"order_vals": {"plan_id": self.plan}, "student_ids": self.students.ids, "group_ids": []}
        with self.assertRaises(ValueError, msg="what does not serialize must reach the check of base_bg"):
            wizard._enqueue_academic_orders(self.students, [entry], False)
