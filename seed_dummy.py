"""Seed dummy data for local development testing."""
import django
import os

os.environ["DJANGO_SETTINGS_MODULE"] = "drilltime_app.settings"
os.environ["DJANGO_DEBUG"] = "1"
django.setup()

from decimal import Decimal
from accounts.models import User, Role
from wells.models import Well
from masterdata.models import HoleSection, MudType, RigSpec
from proposals.models import (
    Proposal, CasingSection, SectionKind, OperationalRate,
    TubingItem, CompletionSpec, FormationMarker,
)


def main():
    print("=== Seeding Dummy Data ===\n")

    # --- Users ---
    users = [
        ("engineer1", "pass", Role.ENGINEER, "Budi Santoso", "Drilling Engineer III"),
        ("engineer2", "pass", Role.ENGINEER, "Andi Wijaya", "Drilling Engineer II"),
        ("supervisor1", "pass", Role.SUPERVISOR, "Pak Hendra", "Drilling Supervisor"),
        ("manager1", "pass", Role.MANAGEMENT, "Pak Direktur", "VP Drilling"),
        ("admin", "admin", Role.ADMIN, "System Admin", "IT Administrator"),
    ]
    for username, password, role, full_name, position in users:
        user, created = User.objects.get_or_create(
            username=username,
            defaults={
                "role": role,
                "full_name": full_name,
                "position": position,
            },
        )
        if created:
            user.set_password(password)
            user.save()
            print(f"  User created: {username} ({role})")
        else:
            print(f"  User exists: {username}")

    # --- Well ---
    well, created = Well.objects.get_or_create(
        name="CLUSTER BDA-G3",
        location="BDA-D1",
        defaults={
            "field": "BANGADUA",
            "basin": "JAWA BARAT",
            "operator": "PT. PERTAMINA EP",
            "contract_area": "INDONESIA / ASSET 3",
            "elevation_m": Decimal("17.81"),
            "target_formation": "LAYER C1",
            "surface_lat": "205732.07",
            "surface_lon": "9272507.39",
            "target_lat": "205730.56",
            "target_lon": "9272499.47",
            "project_type": "DRILLING_COMPLETION",
            "well_type": "DIRECTIONAL",
            "well_category": "DEVELOPMENT",
            "inclination_deg": Decimal("44.58"),
            "azimuth_deg": Decimal("160.09"),
            "kop_m": Decimal("100"),
        },
    )
    if created:
        print(f"  Well created: {well}")
    else:
        print(f"  Well exists: {well}")

    # --- Formation Markers (on Well) ---
    from wells.models import FormationMarker as WellFormationMarker
    markers = [
        ("Cisubuh", 80),
        ("Parigi", 758),
        ("CBA", 1234),
    ]
    for name, depth in markers:
        WellFormationMarker.objects.get_or_create(
            well=well, name=name,
            defaults={"depth_m": depth, "order": markers.index((name, depth))},
        )

    # --- Proposal ---
    engineer = User.objects.get(username="engineer1")
    rig = RigSpec.objects.first()

    proposal, created = Proposal.objects.get_or_create(
        well=well,
        created_by=engineer,
        defaults={
            "title": "Drilling Proposal BDA-D1",
            "rig": rig,
            "date_input": "2026-02-23",
            "spud_date": "2026-11-02",
            "mob_days": Decimal("0"),
            "demob_days": Decimal("0"),
            "dollar_rate": Decimal("16500"),
        },
    )
    if created:
        print(f"  Proposal created: {proposal}")
    else:
        print(f"  Proposal exists: {proposal}")
        return  # Don't re-seed sections if proposal already exists

    # --- Operational Rates ---
    rates = [
        (1, "LENGTH PER STAND", Decimal("28.5"), "MTR"),
        (2, "RATE FOR RIH/POOH BHA & TBG", Decimal("7"), "MIN/STDS"),
        (3, "RATE FOR RUNNING CASING", Decimal("12"), "MIN/JTS"),
        (4, "RATE FOR STAND-UP", Decimal("10"), "MIN/STDS"),
        (5, "LENGTH PER JOINT", Decimal("9.5"), "MTR/JTS"),
    ]
    for order, name, value, unit in rates:
        OperationalRate.objects.create(
            proposal=proposal, order=order,
            rate_name=name, value=value, unit=unit,
        )
    print("  Operational rates created: 5")

    # --- Casing Sections ---
    mud_gel = MudType.objects.filter(name__icontains="Gel").first()
    mud_kcl = MudType.objects.filter(name__icontains="KCL").first()
    mud_hpwbm = MudType.objects.filter(name__icontains="HPWBM").first()

    hs_26 = HoleSection.objects.filter(size_inch=26).first()
    hs_17 = HoleSection.objects.filter(size_inch=Decimal("17.5")).first()
    hs_12 = HoleSection.objects.filter(size_inch=Decimal("12.25")).first()
    hs_8 = HoleSection.objects.filter(size_inch=Decimal("8.5")).first()

    sections_data = [
        # (order, kind, hole_section, od, weight, id_csg, depth, tol, mud, sg_from, sg_to, rate, casing_type, thread, range_spec, section_type)
        (1, SectionKind.PRE_SPUD, None, None, None, None, None, None, None, None, None, 0, "", "", "", "PRESPUD PREPARATION W/ ENDURANCE TEST"),
        (2, SectionKind.DRILLING, hs_26, Decimal("20"), Decimal("94"), None, Decimal("80"), None, mud_kcl, Decimal("1.05"), Decimal("1.13"), 250, "K-55", "", "", "DRILLING 26\"_Vers.A2"),
        (3, SectionKind.DRILLING, hs_17, Decimal("13.375"), Decimal("54.5"), Decimal("12.5"), Decimal("734"), None, mud_hpwbm, Decimal("1.20"), Decimal("1.31"), 200, "K-55", "BTC", "R-3", "DRILLING 17-1/2\"_Vers.A2/AFTER ENDU TEST"),
        (4, SectionKind.DRILLING, hs_12, Decimal("9.625"), Decimal("40"), Decimal("8.75"), Decimal("1187"), None, mud_hpwbm, Decimal("1.06"), Decimal("1.06"), 200, "K-55", "BTC", "R-3", "DRILLING 12-1/4\"_Vers.A3/STD"),
        (5, SectionKind.DRILLING, hs_8, Decimal("7"), Decimal("26"), Decimal("2.8"), Decimal("1639"), Decimal("1117"), mud_hpwbm, Decimal("1.15"), Decimal("1.20"), 200, "K-55", "BTC", "R-3", "DRILLING 8-1/2\"_Vers.A3/STD"),
        (6, SectionKind.COMPLETION, None, None, None, None, None, None, None, None, None, 0, "", "", "", "COMPLETION_Vers.A3/STD Liner"),
        (7, SectionKind.RIG_RELEASE, None, None, None, None, None, None, None, None, None, 0, "", "", "", "RIG RELEASE"),
    ]

    for order, kind, hs, od, weight, id_csg, depth, tol, mud, sg_from, sg_to, rate, ctype, thread, rng, stype in sections_data:
        CasingSection.objects.create(
            proposal=proposal,
            order=order,
            section_kind=kind,
            hole_section=hs,
            od_csg=od,
            weight_lbs_ft=weight,
            id_csg=id_csg,
            depth_m=depth,
            top_of_liner_m=tol,
            mud_type=mud,
            sg_from=sg_from,
            sg_to=sg_to,
            drilling_rate_m_per_day=rate,
            is_completion=(kind == SectionKind.COMPLETION),
            casing_type=ctype,
            thread=thread,
            range_spec=rng,
            section_type=stype,
        )
    print(f"  Casing sections created: {len(sections_data)}")

    # --- Tubing Items ---
    tubing_data = [
        (1, Decimal("3.5"), Decimal("3.5"), Decimal("9.3"), Decimal("9.5"), Decimal("1639")),
        (2, Decimal("2.875"), Decimal("2.875"), Decimal("6.5"), Decimal("9.5"), Decimal("1639")),
        (3, Decimal("2.375"), Decimal("2.375"), Decimal("4.6"), Decimal("9.5"), Decimal("1639")),
    ]
    for order, od, id_inch, weight, avg_len, depth in tubing_data:
        TubingItem.objects.create(
            proposal=proposal, order=order,
            od_inch=od, id_inch=id_inch, weight_lbs_ft=weight,
            avg_length_m=avg_len, depth_md=depth,
        )
    print("  Tubing items created: 3")

    # --- Completion Spec ---
    CompletionSpec.objects.create(
        proposal=proposal,
        salt_type="CaCl2",
        sg=Decimal("1.2"),
        yield_value=Decimal("101.8"),
        volume=None,
        packaging_kg_per_sax=Decimal("50"),
    )
    print("  Completion spec created")

    # --- Formation Markers (on Proposal) ---
    proposal_markers = [
        (0, "Cisubuh", Decimal("80")),
        (1, "Parigi", Decimal("758")),
        (2, "CBA", Decimal("1234")),
    ]
    for order, name, depth in proposal_markers:
        FormationMarker.objects.create(
            proposal=proposal, order=order, name=name, depth_md=depth,
        )
    print("  Formation markers created: 3")

    print(f"\n=== Done! ===")
    print(f"\nLogin credentials:")
    print(f"  Engineer:   engineer1 / pass")
    print(f"  Supervisor: supervisor1 / pass")
    print(f"  Manager:    manager1 / pass")
    print(f"  Admin:      admin / admin")
    print(f"\nURL: http://127.0.0.1:8000/")


if __name__ == "__main__":
    main()
