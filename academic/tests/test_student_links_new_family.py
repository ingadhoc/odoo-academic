##############################################################################
# For copyright and license notices, see __manifest__.py file in module root
# directory
##############################################################################
from odoo import Command
from odoo.tests.common import TransactionCase, tagged

LINK_FIELDS_SPEC = {
    "sequence": {},
    "company_id": {"fields": {"display_name": {}}},
    "partner_id": {"fields": {"display_name": {}}},
    "relationship_id": {"fields": {"display_name": {}}},
    "role_ids": {"fields": {"display_name": {}, "color": {}}},
    "note": {},
}
STUDENT_FIELDS_SPEC = {
    "name": {},
    "company_id": {"fields": {"display_name": {}}},
    "partner_type": {},
    "parent_id": {"fields": {"display_name": {}}},
    "links_by_student": {},
    "parent_links_by_student": {},
    "student_link_ids": {"fields": LINK_FIELDS_SPEC},
}
FAMILY_FIELDS_SPEC = {
    "name": {},
    "partner_type": {},
    "is_company": {},
    "company_id": {"fields": {"display_name": {}}},
    "links_by_student": {},
    "parent_links_by_student": {},
    "parent_id": {"fields": {"display_name": {}}},
    "student_ids": {"fields": STUDENT_FIELDS_SPEC},
    "student_link_ids": {"fields": LINK_FIELDS_SPEC},
}


@tagged("post_install", "-at_install")
class TestStudentLinksNewFamily(TransactionCase):
    """A family, its student and its contacts loaded in one go, before saving."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.paying_role = cls.env.ref("academic.paying_role")
        cls.other_role = cls.env["res.partner.role"].create({"name": "Test New Family Role"})
        cls.relationship = cls.env["res.partner.relationship"].create({"name": "Test New Family Relationship"})
        cls.contact = cls.env["res.partner"].create(
            {"name": "Test New Family Contact", "partner_type": "parent", "vat": "20333333334"}
        )

    def _link_values(self, role_commands):
        return {
            "sequence": 10,
            "company_id": self.env.company.id,
            "partner_id": self.contact.id,
            "relationship_id": self.relationship.id,
            "role_ids": role_commands,
            "note": False,
        }

    def _form_values(self, student_link_commands):
        """What the client sends: an unsaved student whose links came back on id 0."""
        return {
            "name": "Test New Family",
            "partner_type": "family",
            "is_company": True,
            "company_id": self.env.company.id,
            "links_by_student": False,
            "parent_links_by_student": False,
            "parent_id": False,
            "student_ids": [
                [
                    0,
                    "virtual_student",
                    {
                        "name": "Test New Family Student",
                        "company_id": self.env.company.id,
                        "partner_type": "student",
                        "parent_id": False,
                        "links_by_student": False,
                        "parent_links_by_student": False,
                        "student_link_ids": student_link_commands,
                    },
                ]
            ],
            "student_link_ids": [
                [0, "virtual_link", self._link_values([[6, False, [self.paying_role.id, self.other_role.id]]])]
            ],
        }

    def test_01_second_role_on_an_unsaved_family_does_not_break_the_onchange(self):
        """The student's links travel back on id 0, and the onchange diff used to raise on them."""
        for case, student_link_commands in [
            ("update", [[1, 0, self._link_values([[4, self.paying_role.id]])]]),
            (
                "create and update",
                [
                    [0, 0, self._link_values([])],
                    [1, 0, self._link_values([[4, self.paying_role.id]])],
                ],
            ),
            ("link", [[4, 0]]),
        ]:
            with self.subTest(case=case):
                self.env["res.partner"].onchange(
                    self._form_values(student_link_commands), ["student_link_ids"], FAMILY_FIELDS_SPEC
                )

    def test_02_saving_a_new_family_leaves_the_student_with_the_family_roles(self):
        """The form sends the student's links empty, and the student must still get them."""
        family = self.env["res.partner"].create(
            {
                "name": "Test New Family",
                "partner_type": "family",
                "is_company": True,
                "student_ids": [
                    Command.create(
                        {
                            "name": "Test New Family Student",
                            "partner_type": "student",
                            "student_link_ids": [],
                        }
                    )
                ],
                "student_link_ids": [
                    Command.create(
                        {
                            "partner_id": self.contact.id,
                            "relationship_id": self.relationship.id,
                            "role_ids": [Command.set((self.paying_role | self.other_role).ids)],
                        }
                    )
                ],
            }
        )

        student = family.student_ids
        self.assertEqual(student.student_link_ids.partner_id, self.contact)
        self.assertEqual(student.student_link_ids.role_ids, self.paying_role | self.other_role)
        self.assertEqual(student.payment_responsible_ids, self.contact)

    def test_03_student_added_with_links_by_student_starts_from_the_family(self):
        """With the links kept per student, a new student still starts from the family ones."""
        family = self.env["res.partner"].create(
            {
                "name": "Test New Family",
                "partner_type": "family",
                "is_company": True,
                "links_by_student": True,
                "student_ids": [Command.create({"name": "Test New Family Student", "partner_type": "student"})],
                "student_link_ids": [
                    Command.create(
                        {
                            "partner_id": self.contact.id,
                            "relationship_id": self.relationship.id,
                            "role_ids": [Command.set((self.paying_role | self.other_role).ids)],
                        }
                    )
                ],
            }
        )

        student = family.student_ids
        self.assertEqual(student.student_link_ids.partner_id, self.contact)
        self.assertEqual(student.student_link_ids.role_ids, self.paying_role | self.other_role)

    def test_04_student_added_to_a_saved_family_that_keeps_links_per_student(self):
        family = self.env["res.partner"].create(
            {
                "name": "Test New Family",
                "partner_type": "family",
                "is_company": True,
                "links_by_student": True,
                "student_link_ids": [
                    Command.create(
                        {
                            "partner_id": self.contact.id,
                            "relationship_id": self.relationship.id,
                            "role_ids": [Command.set(self.paying_role.ids)],
                        }
                    )
                ],
            }
        )

        family.write({"student_ids": [Command.create({"name": "Test New Family Student", "partner_type": "student"})]})

        student = family.student_ids
        self.assertEqual(student.student_link_ids.partner_id, self.contact)
        self.assertEqual(student.student_link_ids.role_ids, self.paying_role)
