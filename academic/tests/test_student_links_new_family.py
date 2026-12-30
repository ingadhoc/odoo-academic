<<<<<<< HEAD
||||||| MERGE BASE
=======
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
        cls.other_contact = cls.env["res.partner"].create(
            {"name": "Test New Family Other Contact", "partner_type": "parent", "vat": "20444444445"}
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

    def test_04_sibling_added_to_a_family_that_already_kept_links_per_student_starts_empty(self):
        """Once the family keeps the links per student, each student gets its own loaded."""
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

        self.assertFalse(family.student_ids.student_link_ids)

    def test_05_student_contact_and_the_tick_in_the_same_save(self):
        """The contact arrives in the same save: the student has to get that one, not the old ones."""
        family = self.env["res.partner"].create(
            {"name": "Test New Family", "partner_type": "family", "is_company": True}
        )

        family.write(
            {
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

    def _family_keeping_links_per_student(self, roles):
        return self.env["res.partner"].create(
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
                            "role_ids": [Command.set(roles.ids)],
                        }
                    )
                ],
            }
        )

    def test_06_imported_student_keeps_the_role_that_came_with_it(self):
        """The import brings the same contact with another role: that role is the one that counts."""
        family = self._family_keeping_links_per_student(self.other_role)

        result = self.env["res.partner"]._create_academic_structure(
            {},
            {"name": "Test New Family Imported Student"},
            [{"partner_id": self.contact, "relationship_id": self.relationship.id, "role_ids": self.paying_role.ids}],
            family=family,
            company_id=family.company_id.id,
        )

        student = result["student"]
        self.assertEqual(student.student_link_ids.partner_id, self.contact)
        self.assertEqual(student.student_link_ids.role_ids, self.paying_role)

    def test_07_imported_student_does_not_end_with_two_payment_responsibles(self):
        family = self._family_keeping_links_per_student(self.paying_role)

        result = self.env["res.partner"]._create_academic_structure(
            {},
            {"name": "Test New Family Imported Student"},
            [
                {
                    "partner_id": self.other_contact,
                    "relationship_id": self.relationship.id,
                    "role_ids": self.paying_role.ids,
                }
            ],
            family=family,
            company_id=family.company_id.id,
        )

        student = result["student"]
        self.assertEqual(student.student_link_ids.partner_id, self.other_contact)
        self.assertEqual(student.payment_responsible_ids, self.other_contact)

    def test_08_student_created_with_its_own_contacts_keeps_them(self):
        """The family has no contacts: what was loaded on the student must not be wiped."""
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
                ],
            }
        )

        student = family.student_ids
        self.assertEqual(student.student_link_ids.partner_id, self.contact)
        self.assertEqual(student.student_link_ids.role_ids, self.paying_role)

>>>>>>> FORWARD PORTED
