from datetime import datetime, timedelta, timezone
from sqlalchemy.orm import Session
from app.models import (
    AuditLog,
    Branch,
    Call,
    CustomerInteraction,
    Disposition,
    FollowUp,
    Lead,
    TelephonyConfig,
    User,
)
from app.security import hash_password
from app.storage import ensure_storage_dirs, generate_synthetic_wav_recording


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def seed_database(db: Session) -> None:
    ensure_storage_dirs()
    if db.query(User).count() > 0:
        return

    pwd_hash = hash_password("Password@123")

    if not db.query(TelephonyConfig).filter(TelephonyConfig.id == "CENTRAL_TELEPHONY").first():
        db.add(
            TelephonyConfig(
                id="CENTRAL_TELEPHONY",
                provider="SIMULATOR",
                account_sid="EXOTEL_DEMO_ACCOUNT_PLACEHOLDER",
                api_key="demo_key_placeholder",
                api_secret="demo_secret_placeholder",
                subdomain="api.exotel.com",
                incoming_number="+918045681000",
                outgoing_number="+918045682000",
                ivr_greeting_text=(
                    "Thank you for calling MY CONNECT. Enter your executive 4-digit extension "
                    "or stay on the line for your relationship manager."
                ),
                routing_mode="CRM_OWNER_FIRST",
                auto_record_all=True,
                webhook_secret="myconnect_webhook_secret_token",
                is_active=True,
            )
        )

    mumbai = Branch(
        name="Mumbai Central Hub",
        code="MUM",
        city="Mumbai",
        state="Maharashtra",
        address="One BKC, Bandra East, Mumbai 400051",
        extension_prefix=1000,
        next_extension_seq=5,
        is_active=True,
    )
    delhi = Branch(
        name="Delhi NCR Operations",
        code="DEL",
        city="New Delhi",
        state="Delhi",
        address="Connaught Place, Block B, New Delhi 110001",
        extension_prefix=2000,
        next_extension_seq=4,
        is_active=True,
    )
    bengaluru = Branch(
        name="Bengaluru South Desk",
        code="BLR",
        city="Bengaluru",
        state="Karnataka",
        address="Indiranagar 100ft Road, Bengaluru 560038",
        extension_prefix=3000,
        next_extension_seq=3,
        is_active=True,
    )
    db.add_all([mumbai, delhi, bengaluru])
    db.flush()

    super_admin = User(
        name="Vikramaditya Rao",
        email="superadmin@myconnect.in",
        phone="+919820000001",
        password_hash=pwd_hash,
        role="SUPER_ADMIN",
        extension="0001",
        presence="ONLINE",
        daily_call_target=0,
    )
    mum_admin = User(
        name="Meera Kulkarni",
        email="mumbai.admin@myconnect.in",
        phone="+919820001001",
        password_hash=pwd_hash,
        role="BRANCH_ADMIN",
        branch_id=mumbai.id,
        extension="1001",
        presence="ONLINE",
        daily_call_target=0,
    )
    mum_tl = User(
        name="Rohan Deshmukh",
        email="rohan.tl@myconnect.in",
        phone="+919820001002",
        password_hash=pwd_hash,
        role="TEAM_LEADER",
        branch_id=mumbai.id,
        extension="1002",
        presence="ONLINE",
        daily_call_target=20,
    )
    del_admin = User(
        name="Siddharth Malhotra",
        email="delhi.admin@myconnect.in",
        phone="+919811002001",
        password_hash=pwd_hash,
        role="BRANCH_ADMIN",
        branch_id=delhi.id,
        extension="2001",
        presence="ONLINE",
        daily_call_target=0,
    )
    del_tl = User(
        name="Neha Kapoor",
        email="neha.tl@myconnect.in",
        phone="+919811002002",
        password_hash=pwd_hash,
        role="TEAM_LEADER",
        branch_id=delhi.id,
        extension="2002",
        presence="ONLINE",
        daily_call_target=20,
    )
    blr_admin = User(
        name="Divya Nair",
        email="blr.admin@myconnect.in",
        phone="+919845003001",
        password_hash=pwd_hash,
        role="BRANCH_ADMIN",
        branch_id=bengaluru.id,
        extension="3001",
        presence="ONLINE",
        daily_call_target=0,
    )
    db.add_all([super_admin, mum_admin, mum_tl, del_admin, del_tl, blr_admin])
    db.flush()

    mum_emp1 = User(
        name="Ananya Sharma",
        email="ananya@myconnect.in",
        phone="+919820001003",
        password_hash=pwd_hash,
        role="EMPLOYEE",
        branch_id=mumbai.id,
        team_leader_id=mum_tl.id,
        extension="1003",
        presence="ONLINE",
        daily_call_target=45,
    )
    mum_emp2 = User(
        name="Karan Mehta",
        email="karan@myconnect.in",
        phone="+919820001004",
        password_hash=pwd_hash,
        role="EMPLOYEE",
        branch_id=mumbai.id,
        team_leader_id=mum_tl.id,
        extension="1004",
        presence="ONLINE",
        daily_call_target=45,
    )
    del_emp1 = User(
        name="Arjun Verma",
        email="arjun@myconnect.in",
        phone="+919811002003",
        password_hash=pwd_hash,
        role="EMPLOYEE",
        branch_id=delhi.id,
        team_leader_id=del_tl.id,
        extension="2003",
        presence="ONLINE",
        daily_call_target=50,
    )
    blr_emp1 = User(
        name="Pranav Hegde",
        email="pranav@myconnect.in",
        phone="+919845003002",
        password_hash=pwd_hash,
        role="EMPLOYEE",
        branch_id=bengaluru.id,
        extension="3002",
        presence="ONLINE",
        daily_call_target=40,
    )
    db.add_all([mum_emp1, mum_emp2, del_emp1, blr_emp1])
    db.flush()

    now = utc_now()
    two_hours_ago = now - timedelta(hours=2)
    yesterday = now - timedelta(hours=24)
    in_two_hours = now + timedelta(hours=2)
    overdue_time = now - timedelta(hours=3)

    mum_lead1 = Lead(
        branch_id=mumbai.id,
        full_name="Rajeshwar Patel",
        phone="+919821112233",
        email="rajeshwar.patel@patelinfra.in",
        company="Patel Infra Projects",
        city="Mumbai",
        source="EXCEL_IMPORT",
        status="FOLLOW_UP",
        priority="HIGH",
        estimated_value=250000,
        notes="Requested commercial loan quote comparison for Q1 expansion.",
        assigned_to_id=mum_emp1.id,
        team_leader_id=mum_tl.id,
        last_contacted_at=two_hours_ago,
    )
    mum_lead2 = Lead(
        branch_id=mumbai.id,
        full_name="Sneha Gokhale",
        phone="+919822334455",
        email="sneha@kavyaretail.com",
        company="Kavya Retail Chain",
        city="Pune",
        source="WEBSITE",
        status="CONVERTED",
        priority="HIGH",
        estimated_value=420000,
        notes="Approved enterprise onboarding package.",
        assigned_to_id=mum_emp1.id,
        team_leader_id=mum_tl.id,
        last_contacted_at=yesterday,
    )
    mum_lead3 = Lead(
        branch_id=mumbai.id,
        full_name="Harshad Joshi",
        phone="+919823445566",
        email="harshad@joshilogistics.in",
        company="Joshi Logistics",
        city="Thane",
        source="EXCEL_IMPORT",
        status="NEW",
        priority="URGENT",
        estimated_value=180000,
        notes="Fresh high-intent inbound inquiry.",
        assigned_to_id=mum_emp2.id,
        team_leader_id=mum_tl.id,
    )
    mum_lead4 = Lead(
        branch_id=mumbai.id,
        full_name="Farhan Merchant",
        phone="+919824556677",
        company="Merchant Exports",
        city="Navi Mumbai",
        source="MANUAL",
        status="NEW",
        priority="MEDIUM",
        estimated_value=95000,
    )
    del_lead1 = Lead(
        branch_id=delhi.id,
        full_name="Aakash Gupta",
        phone="+919811223344",
        email="aakash@guptamotors.in",
        company="Gupta Motors Pvt Ltd",
        city="Gurugram",
        source="CSV_IMPORT",
        status="CONTACTED",
        priority="HIGH",
        estimated_value=310000,
        assigned_to_id=del_emp1.id,
        team_leader_id=del_tl.id,
        last_contacted_at=two_hours_ago,
    )
    del_lead2 = Lead(
        branch_id=delhi.id,
        full_name="Priyanka Tandon",
        phone="+919811334455",
        company="Tandon MedTech",
        city="Noida",
        source="WEBSITE",
        status="NEW",
        priority="MEDIUM",
        estimated_value=150000,
        assigned_to_id=del_emp1.id,
        team_leader_id=del_tl.id,
    )
    blr_lead1 = Lead(
        branch_id=bengaluru.id,
        full_name="Karthik Subramanian",
        phone="+919845112233",
        company="Deccan Cloud Systems",
        city="Bengaluru",
        source="EXCEL_IMPORT",
        status="FOLLOW_UP",
        priority="HIGH",
        estimated_value=500000,
        assigned_to_id=blr_emp1.id,
        last_contacted_at=yesterday,
    )
    db.add_all([mum_lead1, mum_lead2, mum_lead3, mum_lead4, del_lead1, del_lead2, blr_lead1])
    db.flush()

    rec1 = generate_synthetic_wav_recording("seed-call-1", 4)
    call1 = Call(
        call_sid="MC-SEED-10001",
        branch_id=mumbai.id,
        lead_id=mum_lead1.id,
        employee_id=mum_emp1.id,
        direction="OUTBOUND",
        virtual_number="+918045682000",
        customer_phone=mum_lead1.phone,
        employee_extension=mum_emp1.extension,
        status="COMPLETED",
        started_at=two_hours_ago,
        answered_at=two_hours_ago + timedelta(seconds=4),
        ended_at=two_hours_ago + timedelta(seconds=184),
        duration_seconds=180,
        is_recorded=True,
        recording_key=rec1,
        recording_mime_type="audio/wav",
        recording_duration=180,
        disposition_submitted=True,
        provider="SIMULATOR",
    )
    rec2 = generate_synthetic_wav_recording("seed-call-2", 3)
    call2 = Call(
        call_sid="MC-SEED-10002",
        branch_id=mumbai.id,
        lead_id=mum_lead2.id,
        employee_id=mum_emp1.id,
        direction="INBOUND",
        virtual_number="+918045681000",
        customer_phone=mum_lead2.phone,
        employee_extension=mum_emp1.extension,
        status="COMPLETED",
        started_at=yesterday,
        answered_at=yesterday + timedelta(seconds=3),
        ended_at=yesterday + timedelta(seconds=243),
        duration_seconds=240,
        is_recorded=True,
        recording_key=rec2,
        recording_mime_type="audio/wav",
        recording_duration=240,
        disposition_submitted=True,
        provider="SIMULATOR",
    )
    call3 = Call(
        call_sid="MC-SEED-10003",
        branch_id=mumbai.id,
        lead_id=mum_lead3.id,
        employee_id=mum_emp2.id,
        direction="INBOUND",
        virtual_number="+918045681000",
        customer_phone=mum_lead3.phone,
        employee_extension=mum_emp2.extension,
        status="MISSED",
        started_at=now - timedelta(minutes=45),
        ended_at=now - timedelta(minutes=44),
        duration_seconds=0,
        is_recorded=False,
        disposition_submitted=True,
        provider="SIMULATOR",
    )
    rec3 = generate_synthetic_wav_recording("seed-call-3", 3)
    call_del = Call(
        call_sid="MC-SEED-20001",
        branch_id=delhi.id,
        lead_id=del_lead1.id,
        employee_id=del_emp1.id,
        direction="OUTBOUND",
        virtual_number="+918045682000",
        customer_phone=del_lead1.phone,
        employee_extension=del_emp1.extension,
        status="COMPLETED",
        started_at=two_hours_ago,
        answered_at=two_hours_ago + timedelta(seconds=5),
        ended_at=two_hours_ago + timedelta(seconds=125),
        duration_seconds=120,
        is_recorded=True,
        recording_key=rec3,
        recording_mime_type="audio/wav",
        recording_duration=120,
        disposition_submitted=True,
        provider="SIMULATOR",
    )
    rec4 = generate_synthetic_wav_recording("seed-call-4", 3)
    call_blr = Call(
        call_sid="MC-SEED-30001",
        branch_id=bengaluru.id,
        lead_id=blr_lead1.id,
        employee_id=blr_emp1.id,
        direction="OUTBOUND",
        virtual_number="+918045682000",
        customer_phone=blr_lead1.phone,
        employee_extension=blr_emp1.extension,
        status="COMPLETED",
        started_at=yesterday,
        answered_at=yesterday + timedelta(seconds=4),
        ended_at=yesterday + timedelta(seconds=94),
        duration_seconds=90,
        is_recorded=True,
        recording_key=rec4,
        recording_mime_type="audio/wav",
        recording_duration=90,
        disposition_submitted=True,
        provider="SIMULATOR",
    )
    db.add_all([call1, call2, call3, call_del, call_blr])
    db.flush()

    disp1 = Disposition(
        call_id=call1.id,
        lead_id=mum_lead1.id,
        branch_id=mumbai.id,
        employee_id=mum_emp1.id,
        call_outcome="CONNECTED",
        lead_disposition="CALLBACK_SCHEDULED",
        notes="Customer asked for revised pricing sheet and a follow-up call today.",
        next_follow_up_at=in_two_hours,
    )
    disp2 = Disposition(
        call_id=call2.id,
        lead_id=mum_lead2.id,
        branch_id=mumbai.id,
        employee_id=mum_emp1.id,
        call_outcome="CONNECTED",
        lead_disposition="CONVERTED",
        notes="Agreement signed over the phone; KYC docs collected.",
    )
    disp_del = Disposition(
        call_id=call_del.id,
        lead_id=del_lead1.id,
        branch_id=delhi.id,
        employee_id=del_emp1.id,
        call_outcome="CONNECTED",
        lead_disposition="INTERESTED",
        notes="Requested product demo for Delhi team next week.",
    )
    db.add_all([disp1, disp2, disp_del])
    db.flush()

    db.add_all(
        [
            FollowUp(
                branch_id=mumbai.id,
                lead_id=mum_lead1.id,
                employee_id=mum_emp1.id,
                disposition_id=disp1.id,
                scheduled_at=in_two_hours,
                status="PENDING",
                notes="Send updated rate card and confirm onboarding timeline.",
            ),
            FollowUp(
                branch_id=mumbai.id,
                lead_id=mum_lead3.id,
                employee_id=mum_emp2.id,
                scheduled_at=overdue_time,
                status="PENDING",
                notes="Missed afternoon callback window; needs immediate retry.",
            ),
            CustomerInteraction(
                branch_id=mumbai.id,
                lead_id=mum_lead1.id,
                actor_id=mum_admin.id,
                type="LEAD_CREATED",
                summary="Lead imported via Excel batch and assigned to Ananya Sharma (Ext 1003).",
            ),
            CustomerInteraction(
                branch_id=mumbai.id,
                lead_id=mum_lead1.id,
                actor_id=mum_emp1.id,
                type="CALL_OUTBOUND",
                summary="Outbound call connected via Central DID (+918045682000) for 3m 00s.",
            ),
            CustomerInteraction(
                branch_id=mumbai.id,
                lead_id=mum_lead2.id,
                actor_id=mum_emp1.id,
                type="STATUS_CHANGE",
                summary="Lead status changed to CONVERTED after inbound agreement confirmation.",
            ),
            AuditLog(
                actor_id=super_admin.id,
                action="CENTRAL_TELEPHONY_INITIALIZED",
                entity_type="TelephonyConfig",
                entity_id="CENTRAL_TELEPHONY",
                details='{"incomingNumber":"+918045681000","outgoingNumber":"+918045682000"}',
            ),
        ]
    )
    db.commit()
