"""
Flask Blueprint for every CRM/Dialer/Transactions/Calendar route — the part
of URTO that has zero Playwright/Skip-Trace dependency and is shared
verbatim between the desktop app (app.py) and the hosted phone app
(hosted_app.py, see CLAUDE.md "Hosted CRM/Dialer"). Registering the same
blueprint in both means there is exactly one implementation of this API to
keep correct, not two copies that can drift apart.
"""

import json

from flask import Blueprint, abort, jsonify, request, send_file

import crm

crm_bp = Blueprint("crm_bp", __name__)


@crm_bp.route("/api/crm/clients", methods=["GET"])
def crm_list_clients():
    return jsonify(crm.list_clients())


@crm_bp.route("/api/crm/clients", methods=["POST"])
def crm_create_client():
    data = request.get_json(force=True)
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Name is required"}), 400
    try:
        client = crm.create_client(
            name=name,
            phone=(data.get("phone") or "").strip(),
            contact_info=(data.get("contact_info") or "").strip(),
            address=(data.get("address") or "").strip(),
            frequency_key=data.get("frequency_key"),
            custom_amount=data.get("custom_amount"),
            custom_unit=data.get("custom_unit"),
            list_ids=data.get("list_ids"),
            start_date=(data.get("start_date") or "").strip() or None,
            email=(data.get("email") or "").strip() or None,
            property_info=(data.get("property_info") or "").strip() or None,
        )
    except crm.DuplicatePhoneError as e:
        return jsonify({"error": str(e), "existing_client_id": e.existing_client_id}), 409
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid custom follow-up amount"}), 400
    return jsonify(client)


@crm_bp.route("/api/crm/trash", methods=["GET"])
def crm_list_trash():
    return jsonify({"items": crm.list_trash()})


@crm_bp.route("/api/crm/trash/<int:trash_id>/restore", methods=["POST"])
def crm_restore_trash(trash_id):
    try:
        return jsonify(crm.restore_from_trash(trash_id))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@crm_bp.route("/api/crm/deleted_clients", methods=["GET"])
def crm_list_deleted_clients():
    return jsonify({"deleted": crm.list_deleted_clients()})


@crm_bp.route("/api/crm/deleted_clients/matches", methods=["GET"])
def crm_deleted_client_matches():
    """?q=<JSON list of {name, phone}>. A GET (not a POST) so it's a plain
    read that also works from the PC's offline copy without being queued."""
    try:
        people = json.loads(request.args.get("q") or "[]")
    except ValueError:
        return jsonify({"error": "q must be a JSON list"}), 400
    if not isinstance(people, list):
        return jsonify({"error": "q must be a JSON list"}), 400
    return jsonify({"matches": crm.find_deleted_client_matches(people)})


@crm_bp.route("/api/crm/clients/<int:client_id>", methods=["GET"])
def crm_get_client(client_id):
    client = crm.get_client(client_id)
    if not client:
        abort(404)
    client["notes"] = crm.list_notes(client_id)
    client["list_ids"] = crm.get_client_list_ids(client_id)
    return jsonify(client)


@crm_bp.route("/api/crm/clients/<int:client_id>", methods=["PUT"])
def crm_update_client(client_id):
    data = request.get_json(force=True)
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Name is required"}), 400
    try:
        client = crm.update_client(
            client_id,
            name=name,
            phone=(data.get("phone") or "").strip(),
            contact_info=(data.get("contact_info") or "").strip(),
            address=(data.get("address") or "").strip(),
            frequency_key=data.get("frequency_key"),
            custom_amount=data.get("custom_amount"),
            custom_unit=data.get("custom_unit"),
            list_ids=data.get("list_ids"),
            email=(data.get("email") or "").strip() or None,
        )
    except crm.DuplicatePhoneError as e:
        return jsonify({"error": str(e), "existing_client_id": e.existing_client_id}), 409
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid custom follow-up amount"}), 400
    if not client:
        abort(404)
    return jsonify(client)


@crm_bp.route("/api/crm/clients/<int:client_id>", methods=["DELETE"])
def crm_delete_client(client_id):
    crm.delete_client(client_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/crm/duplicates", methods=["GET"])
def crm_find_duplicates():
    return jsonify(crm.find_duplicate_clients())


@crm_bp.route("/api/crm/duplicates/merge", methods=["POST"])
def crm_merge_duplicates():
    data = request.get_json(force=True)
    keep_id = data.get("keep_id")
    remove_ids = data.get("remove_ids") or []
    if not keep_id or not remove_ids:
        return jsonify({"error": "keep_id and remove_ids are required"}), 400
    result = crm.merge_clients(keep_id, remove_ids)
    if not result:
        return jsonify({"error": "Client to keep not found"}), 404
    return jsonify(result)


@crm_bp.route("/api/crm/clients/<int:client_id>/notes", methods=["POST"])
def crm_add_note(client_id):
    data = request.get_json(force=True)
    text = (data.get("text") or "").strip()
    if not text:
        return jsonify({"error": "Note text is required"}), 400
    if not crm.get_client(client_id):
        abort(404)
    note = crm.add_note(client_id, text)
    return jsonify(note)


@crm_bp.route("/api/crm/clients/<int:client_id>/notes/<int:note_id>", methods=["DELETE"])
def crm_delete_note(client_id, note_id):
    if not crm.delete_note(client_id, note_id):
        abort(404)
    return jsonify({"ok": True})


@crm_bp.route("/api/crm/clients/<int:client_id>/complete_followup", methods=["POST"])
def crm_complete_followup(client_id):
    client = crm.complete_followup(client_id)
    if not client:
        abort(404)
    return jsonify(client)


@crm_bp.route("/api/crm/clients/<int:client_id>/log_call", methods=["POST"])
def crm_log_call(client_id):
    client = crm.log_call(client_id)
    if not client:
        abort(404)
    return jsonify(client)


@crm_bp.route("/api/crm/clients/<int:client_id>/skip_followup", methods=["POST"])
def crm_skip_followup(client_id):
    client = crm.skip_followup(client_id)
    if not client:
        abort(404)
    return jsonify(client)


@crm_bp.route("/api/crm/clients/<int:client_id>/low_importance", methods=["POST"])
def crm_mark_low_importance(client_id):
    client = crm.mark_low_importance(client_id)
    if not client:
        abort(404)
    return jsonify(client)


@crm_bp.route("/api/crm/lead_tiers", methods=["GET"])
def crm_lead_tiers():
    return jsonify(crm.get_lead_tiers())


@crm_bp.route("/api/crm/lead_tiers/<int:tier>", methods=["PUT"])
def crm_lead_tier_text(tier):
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(crm.set_lead_tier_text(tier, data.get("name"), data.get("description")))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@crm_bp.route("/api/crm/lead_tiers/<int:tier>/members", methods=["PUT"])
def crm_lead_tier_add_members(tier):
    data = request.get_json(silent=True) or {}
    ids = data.get("client_ids")
    if not isinstance(ids, list) or not ids:
        return jsonify({"error": "Pick at least one person."}), 400
    try:
        return jsonify(crm.add_clients_to_lead_tier(tier, ids, bool(data.get("undo"))))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@crm_bp.route("/api/crm/clients/<int:client_id>/lead_tier", methods=["PUT"])
def crm_client_lead_tier(client_id):
    data = request.get_json(silent=True) or {}
    try:
        client = crm.set_client_lead_tier(client_id, data.get("tier"), bool(data.get("undo")))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not client:
        abort(404)
    return jsonify(client)


@crm_bp.route("/api/crm/clients/<int:client_id>/call_history", methods=["GET"])
def crm_call_history(client_id):
    if not crm.get_client(client_id):
        abort(404)
    return jsonify(crm.list_call_history(client_id))


@crm_bp.route("/api/crm/contact_lists", methods=["GET"])
def crm_list_contact_lists():
    return jsonify(crm.list_contact_lists())


@crm_bp.route("/api/crm/contact_lists", methods=["POST"])
def crm_create_contact_list():
    data = request.get_json(force=True)
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Name is required"}), 400
    try:
        contact_list = crm.create_contact_list(
            name=name,
            frequency_key=data.get("frequency_key"),
            custom_amount=data.get("custom_amount"),
            custom_unit=data.get("custom_unit"),
            description=data.get("description") or "",
            county=data.get("county") or "miami_dade",
            is_community=bool(data.get("is_community")),
        )
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid custom call schedule amount"}), 400
    return jsonify(contact_list)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>", methods=["GET"])
def crm_get_contact_list(list_id):
    contact_list = crm.get_contact_list(list_id)
    if not contact_list:
        abort(404)
    return jsonify(contact_list)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>/export", methods=["GET"])
def crm_export_contact_list(list_id):
    data = crm.export_contact_list_members(list_id)
    if not data:
        abort(404)
    return jsonify(data)


# Property details (build order #250) -- what the property at an address is
# (type, beds/baths, sq ft, year built), from the county property appraiser.
@crm_bp.route("/api/crm/clients/<int:client_id>/property", methods=["POST"])
def crm_client_property(client_id):
    data = request.get_json(silent=True) or {}
    try:
        c = crm.lookup_client_property(client_id, force=bool(data.get("force")))
    except crm.PropertyLookupError as exc:
        return jsonify({"error": str(exc)}), 502
    if not c:
        abort(404)
    return jsonify(c)


@crm_bp.route("/api/crm/property_lookup", methods=["GET"])
def crm_property_lookup():
    """One-off lookup by address (a Dialer entry that isn't a CRM client)."""
    address = (request.args.get("address") or "").strip()
    try:
        facts = crm.property_facts.lookup(address, (request.args.get("zip") or "").strip(),
                                          county=(request.args.get("county") or "").strip())
    except crm.PropertyLookupError as exc:
        return jsonify({"error": str(exc)}), 502
    return jsonify(facts)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>/property_lookup", methods=["POST"])
def crm_contact_list_property_lookup(list_id):
    if not crm.get_contact_list(list_id):
        abort(404)
    data = request.get_json(silent=True) or {}
    return jsonify(crm.start_property_job(list_id, force=bool(data.get("force"))))


@crm_bp.route("/api/crm/property_jobs/<job_id>", methods=["GET"])
def crm_property_job(job_id):
    job = crm.get_property_job(job_id)
    if not job:
        abort(404)
    return jsonify(job)


@crm_bp.route("/api/crm/property_jobs/<job_id>/cancel", methods=["POST"])
def crm_property_job_cancel(job_id):
    job = crm.cancel_property_job(job_id)
    if not job:
        abort(404)
    return jsonify(job)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>", methods=["PUT"])
def crm_update_contact_list(list_id):
    data = request.get_json(force=True)
    name = (data.get("name") or "").strip()
    if not name:
        return jsonify({"error": "Name is required"}), 400
    try:
        contact_list = crm.update_contact_list(
            list_id,
            name=name,
            frequency_key=data.get("frequency_key"),
            custom_amount=data.get("custom_amount"),
            custom_unit=data.get("custom_unit"),
            description=data.get("description") if "description" in data else None,
            county=data.get("county") if "county" in data else None,
            is_community=bool(data.get("is_community")) if "is_community" in data else None,
        )
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid custom call schedule amount"}), 400
    if not contact_list:
        abort(404)
    return jsonify(contact_list)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>/description", methods=["PUT"])
def crm_contact_list_description(list_id):
    data = request.get_json(silent=True) or {}
    contact_list = crm.set_contact_list_description(list_id, data.get("description") or "")
    if not contact_list:
        abort(404)
    return jsonify(contact_list)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>", methods=["DELETE"])
def crm_delete_contact_list(list_id):
    crm.delete_contact_list(list_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/crm/contact_lists/<int:list_id>/members", methods=["POST"])
def crm_set_list_members(list_id):
    data = request.get_json(force=True)
    client_ids = data.get("client_ids") or []
    contact_list = crm.set_list_members(list_id, client_ids)
    if not contact_list:
        abort(404)
    return jsonify(contact_list)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>/members/add", methods=["POST"])
def crm_add_list_members(list_id):
    data = request.get_json(force=True)
    client_ids = data.get("client_ids") or []
    contact_list = crm.add_list_members(list_id, client_ids)
    if not contact_list:
        abort(404)
    return jsonify(contact_list)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>/members/<int:client_id>", methods=["DELETE"])
def crm_remove_list_member(list_id, client_id):
    contact_list = crm.remove_list_member(list_id, client_id)
    if not contact_list:
        abort(404)
    return jsonify(contact_list)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>/complete_round", methods=["POST"])
def crm_complete_list_round(list_id):
    contact_list = crm.complete_list_round(list_id)
    if not contact_list:
        abort(404)
    return jsonify(contact_list)


# ---- Map tab (build order #173) ----

@crm_bp.route("/api/crm/map/data")
def crm_map_data():
    return jsonify(crm.get_map_data())


@crm_bp.route("/api/crm/map/geocode_batch", methods=["POST"])
def crm_map_geocode_batch():
    return jsonify(crm.geocode_pending())


@crm_bp.route("/api/crm/clients/<int:client_id>/map_location", methods=["PUT"])
def crm_place_client(client_id):
    data = request.get_json(force=True) or {}
    try:
        client = crm.place_client_manually(client_id, data.get("lat"), data.get("lng"))
    except (TypeError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    if not client:
        abort(404)
    return jsonify(client)


@crm_bp.route("/api/crm/map/place", methods=["PUT"])
def crm_map_place():
    data = request.get_json(force=True) or {}
    try:
        ok = crm.place_on_map_manually(data.get("kind"), int(data.get("id") or 0), data.get("lat"), data.get("lng"))
    except (TypeError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    if not ok:
        abort(404)
    return jsonify({"ok": True})


@crm_bp.route("/api/crm/map/community/<int:list_id>")
def crm_map_community(list_id):
    data = crm.get_map_community(list_id)
    if not data:
        abort(404)
    return jsonify(data)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>/boundary", methods=["PUT"])
def crm_set_list_boundary(list_id):
    data = request.get_json(force=True) or {}
    try:
        contact_list = crm.set_contact_list_boundary(list_id, data.get("boundary"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not contact_list:
        abort(404)
    return jsonify(contact_list)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>/community", methods=["PUT"])
def crm_set_list_community(list_id):
    data = request.get_json(force=True) or {}
    contact_list = crm.set_contact_list_community(list_id, bool(data.get("is_community")))
    if not contact_list:
        abort(404)
    return jsonify(contact_list)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>/commercial", methods=["PUT"])
def crm_set_list_commercial(list_id):
    data = request.get_json(force=True) or {}
    contact_list = crm.set_contact_list_commercial(list_id, bool(data.get("is_commercial")), data.get("asset_class"))
    if not contact_list:
        abort(404)
    return jsonify(contact_list)


@crm_bp.route("/api/crm/contact_lists/<int:list_id>/cre_units", methods=["GET"])
def crm_list_cre_units(list_id):
    return jsonify(crm.list_cre_units(list_id))


@crm_bp.route("/api/crm/contact_lists/<int:list_id>/cre_units", methods=["POST"])
def crm_create_cre_unit(list_id):
    try:
        unit = crm.create_cre_unit(list_id, request.get_json(force=True) or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not unit:
        abort(404)
    return jsonify(unit)


@crm_bp.route("/api/crm/cre_units/<int:unit_id>", methods=["PUT"])
def crm_update_cre_unit(unit_id):
    try:
        unit = crm.update_cre_unit(unit_id, request.get_json(force=True) or {})
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not unit:
        abort(404)
    return jsonify(unit)


@crm_bp.route("/api/crm/cre_units/<int:unit_id>", methods=["DELETE"])
def crm_delete_cre_unit(unit_id):
    crm.delete_cre_unit(unit_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/crm/contact_lists/import_vcard", methods=["POST"])
def crm_import_vcard():
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
    name = (request.form.get("name") or "").strip()
    if not name:
        return jsonify({"error": "List name is required"}), 400
    address = (request.form.get("address") or "").strip()
    try:
        raw_text = request.files["file"].read().decode("utf-8", errors="replace")
        contact_list = crm.import_contact_list_file(
            name=name,
            address=address,
            frequency_key=request.form.get("frequency_key"),
            custom_amount=request.form.get("custom_amount"),
            custom_unit=request.form.get("custom_unit"),
            raw_text=raw_text,
        )
    except (ValueError, TypeError):
        return jsonify({"error": "Invalid custom call schedule amount"}), 400
    if not contact_list:
        return jsonify({"error": "No contacts with both a name and phone number were found in that file."}), 400
    return jsonify(contact_list)


@crm_bp.route("/api/crm/import_recurring_csv/preview", methods=["POST"])
def crm_import_recurring_csv_preview():
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
    raw_text = request.files["file"].read().decode("utf-8", errors="replace")
    rows = crm.preview_recurring_followups_csv(raw_text)
    if rows is None:
        return jsonify({"error": "File doesn't match the expected recurring-follow-up export columns."}), 400
    return jsonify({"rows": rows})


@crm_bp.route("/api/crm/import_recurring_csv", methods=["POST"])
def crm_import_recurring_csv():
    if "file" not in request.files:
        return jsonify({"error": "No file uploaded"}), 400
    raw_text = request.files["file"].read().decode("utf-8", errors="replace")
    selected_indices = None
    raw_indices = request.form.get("selected_indices")
    if raw_indices is not None:
        try:
            selected_indices = set(json.loads(raw_indices))
        except (ValueError, TypeError):
            return jsonify({"error": "Invalid selected_indices"}), 400
    result = crm.import_recurring_followups_csv(raw_text, selected_indices=selected_indices)
    return jsonify(result)


@crm_bp.route("/api/crm/events", methods=["POST"])
def crm_create_event():
    data = request.get_json(force=True)
    title = (data.get("title") or "").strip()
    date_str = (data.get("date") or "").strip()
    if not title or not date_str:
        return jsonify({"error": "Title and date are required"}), 400
    client_id = data.get("client_id") or None
    if client_id and not crm.get_client(client_id):
        return jsonify({"error": "Client not found"}), 404
    list_id = data.get("list_id") or None
    if list_id and not crm.get_contact_list(list_id):
        return jsonify({"error": "Contact list not found"}), 404
    try:
        event = crm.create_event(
            client_id=client_id, list_id=list_id, title=title, date_str=date_str,
            time_str=(data.get("time") or "").strip(), notes=(data.get("notes") or "").strip(),
            address=(data.get("address") or "").strip(),
            meeting_type=(data.get("meeting_type") or "physical").strip(),
            meeting_provider=(data.get("meeting_provider") or "").strip() or None,
            attendee_email=(data.get("attendee_email") or "").strip() or None,
            rolls=(bool(data["rolls"]) if "rolls" in data and data["rolls"] is not None else None),
        )
    except RuntimeError as e:
        # create_virtual_meeting() raises this for anything meeting-
        # creation-specific (not connected, a real provider API failure)
        # -- nothing was written, so this is safe to just report back.
        return jsonify({"error": str(e)}), 502
    return jsonify(event)


@crm_bp.route("/api/crm/events/<int:event_id>", methods=["PUT"])
def crm_update_event(event_id):
    data = request.get_json(force=True)
    title = (data.get("title") or "").strip()
    date_str = (data.get("date") or "").strip()
    if not title or not date_str:
        return jsonify({"error": "Title and date are required"}), 400
    client_id = data.get("client_id") or None
    if client_id and not crm.get_client(client_id):
        return jsonify({"error": "Client not found"}), 404
    list_id = data.get("list_id") or None
    if list_id and not crm.get_contact_list(list_id):
        return jsonify({"error": "Contact list not found"}), 404
    try:
        event = crm.update_event(
            event_id, client_id=client_id, list_id=list_id, title=title, date_str=date_str,
            time_str=(data.get("time") or "").strip(), notes=(data.get("notes") or "").strip(),
            address=(data.get("address") or "").strip(),
            meeting_type=(data.get("meeting_type") or "physical").strip(),
            meeting_provider=(data.get("meeting_provider") or "").strip() or None,
            attendee_email=(data.get("attendee_email") or "").strip() or None,
            rolls=(bool(data["rolls"]) if "rolls" in data and data["rolls"] is not None else None),
        )
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 502
    if not event:
        abort(404)
    return jsonify(event)


@crm_bp.route("/api/crm/events/<int:event_id>", methods=["DELETE"])
def crm_delete_event(event_id):
    crm.delete_event(event_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/crm/followups/today")
def crm_followups_today():
    return jsonify(crm.get_today_followups())


@crm_bp.route("/api/crm/followups/missed")
def crm_followups_missed():
    return jsonify(crm.get_missed_followups())


@crm_bp.route("/api/backup/status")
def backup_status():
    return jsonify(crm.get_backup_status())


@crm_bp.route("/api/crm/meeting_providers/status")
def meeting_providers_status():
    return jsonify(crm.get_meeting_provider_status())


@crm_bp.route("/api/backup/run", methods=["POST"])
def backup_run():
    # Runs in the background; the page polls /api/backup/status until
    # backup_running goes false (a full pass can take a while on Render).
    started = crm.start_backup_in_background("manual")
    return jsonify({"started": started, **crm.get_backup_status()})


@crm_bp.route("/api/backup/google_drive_dir", methods=["POST"])
def set_google_drive_dir():
    path = (request.get_json(force=True) or {}).get("path", "").strip()
    if not path:
        return jsonify({"error": "Enter a folder path."}), 400
    try:
        crm.set_google_drive_dir(path)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(crm.get_backup_status())


@crm_bp.route("/api/backup/health")
def backup_health():
    return jsonify(crm.check_data_health())


@crm_bp.route("/api/backup/offline_copy")
def backup_offline_copy():
    # The desktop app's offline copy (see offline_mode.py). Answers 304 when
    # nothing has changed since the copy the desktop already has.
    etag = crm.offline_copy_etag()
    if request.headers.get("If-None-Match") == etag:
        return "", 304, {"ETag": etag}
    data = crm.make_offline_copy_bytes()
    return data, 200, {"Content-Type": "application/x-sqlite3", "ETag": etag, "Cache-Control": "no-store"}


@crm_bp.route("/api/backup/recover_history/scan", methods=["POST"])
def backup_recover_scan():
    return jsonify(crm.public_scan(crm.scan_backups_for_recovery()))


@crm_bp.route("/api/backup/recover_history/apply", methods=["POST"])
def backup_recover_apply():
    keys = (request.get_json(force=True, silent=True) or {}).get("people", [])
    return jsonify(crm.apply_backup_recovery(keys))


@crm_bp.route("/api/backup/snapshots")
def backup_snapshots():
    return jsonify(crm.list_available_snapshots())


@crm_bp.route("/api/backup/restore", methods=["POST"])
def backup_restore():
    path = (request.get_json(force=True) or {}).get("path", "").strip()
    if not path:
        return jsonify({"error": "No backup file specified."}), 400
    try:
        result = crm.restore_from_snapshot(path)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(result)


@crm_bp.route("/api/text_presets", methods=["GET"])
def get_text_presets():
    return jsonify(crm.list_text_presets())


@crm_bp.route("/api/text_presets", methods=["POST"])
def create_text_preset():
    text = (request.get_json(force=True) or {}).get("text", "").strip()
    if not text:
        return jsonify({"error": "Type a message first."}), 400
    return jsonify(crm.add_text_preset(text)), 201


@crm_bp.route("/api/text_presets/<int:preset_id>", methods=["DELETE"])
def remove_text_preset(preset_id):
    crm.delete_text_preset(preset_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/text_presets/sequences", methods=["GET"])
def get_text_sequences():
    return jsonify(crm.list_text_sequences())


@crm_bp.route("/api/text_presets/sequences", methods=["POST"])
def create_text_sequence():
    data = request.get_json(force=True) or {}
    try:
        return jsonify(crm.create_text_sequence(data.get("name"), data.get("steps"), data.get("steps_es"))), 201
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@crm_bp.route("/api/text_presets/sequences/<int:sequence_id>", methods=["PUT"])
def update_text_sequence(sequence_id):
    data = request.get_json(force=True) or {}
    try:
        return jsonify(crm.update_text_sequence(sequence_id, data.get("name"), data.get("steps"), data.get("steps_es")))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except LookupError as e:
        return jsonify({"error": str(e)}), 404


@crm_bp.route("/api/text_presets/sequences/<int:sequence_id>", methods=["DELETE"])
def delete_text_sequence(sequence_id):
    crm.delete_text_sequence(sequence_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/text_presets/sequences/<int:sequence_id>/progress", methods=["GET"])
def text_sequence_progress(sequence_id):
    try:
        return jsonify(crm.get_sequence_progress(
            sequence_id, request.args.get("phone", ""), request.args.get("client_id", type=int)))
    except LookupError as e:
        return jsonify({"error": str(e)}), 404


@crm_bp.route("/api/text_presets/sequences/<int:sequence_id>/sends", methods=["POST"])
def text_sequence_record_send(sequence_id):
    data = request.get_json(force=True) or {}
    try:
        return jsonify(crm.record_sequence_send(
            sequence_id, data.get("phone", ""), data.get("client_id"), data.get("name", ""),
            data.get("step_index"), data.get("language", "en"))), 201
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except LookupError as e:
        return jsonify({"error": str(e)}), 404


@crm_bp.route("/api/text_presets/sequences/<int:sequence_id>/sends/undo", methods=["POST"])
def text_sequence_undo_send(sequence_id):
    data = request.get_json(force=True) or {}
    try:
        return jsonify(crm.undo_sequence_send(sequence_id, data.get("phone", ""), data.get("client_id")))
    except LookupError as e:
        return jsonify({"error": str(e)}), 404


@crm_bp.route("/api/crm/skiptrace_results", methods=["GET"])
def crm_skiptrace_list():
    return jsonify(crm.list_skiptrace_results(include_all=request.args.get("all") == "1"))


@crm_bp.route("/api/crm/skiptrace_results", methods=["POST"])
def crm_skiptrace_add():
    data = request.get_json(force=True) or {}
    try:
        result = crm.add_skiptrace_rows(
            data.get("batch_id", ""), data.get("batch_name", ""),
            data.get("batch_started_at", ""), data.get("rows") or [],
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(result)


@crm_bp.route("/api/crm/skiptrace_results/resolve", methods=["POST"])
def crm_skiptrace_resolve():
    data = request.get_json(force=True) or {}
    try:
        result = crm.resolve_skiptrace_results(data.get("ids") or [], data.get("action", ""))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(result)


@crm_bp.route("/api/crm/skiptrace_results/resolve_batch", methods=["POST"])
def crm_skiptrace_resolve_batch():
    data = request.get_json(force=True) or {}
    try:
        result = crm.resolve_skiptrace_batch_rows(
            data.get("batch_id", ""), data.get("row_indices") or [], data.get("action", ""),
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(result)


@crm_bp.route("/api/crm/calendar")
def crm_calendar():
    try:
        year = int(request.args.get("year"))
        month = int(request.args.get("month"))
    except (TypeError, ValueError):
        return jsonify({"error": "year and month are required"}), 400
    return jsonify(crm.get_calendar_events(year, month))


# ===================== Transaction Manager =====================

@crm_bp.route("/api/txn/types")
def txn_types():
    return jsonify([{"key": k, "label": label} for k, label in crm.TRANSACTION_TYPES])


@crm_bp.route("/api/txn/document_types")
def txn_document_types():
    txn_type = request.args.get("type", "")
    if txn_type not in crm.TRANSACTION_TYPE_KEYS:
        return jsonify({"error": "Unknown or missing transaction type"}), 400
    return jsonify(crm.list_document_types(txn_type))


@crm_bp.route("/api/txn/document_types", methods=["POST"])
def txn_add_document_type():
    data = request.get_json(force=True)
    txn_type = data.get("transaction_type", "")
    name = (data.get("name") or "").strip()
    if txn_type not in crm.TRANSACTION_TYPE_KEYS:
        return jsonify({"error": "Unknown or missing transaction type"}), 400
    if not name:
        return jsonify({"error": "Document name is required"}), 400
    return jsonify(crm.add_document_type(txn_type, name))


@crm_bp.route("/api/txn/document_types/<int:doc_type_id>", methods=["DELETE"])
def txn_delete_document_type(doc_type_id):
    crm.delete_document_type(doc_type_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/txn/document_types/<int:doc_type_id>/contract_flag", methods=["POST"])
def txn_set_document_type_contract_flag(doc_type_id):
    data = request.get_json(force=True)
    updated = crm.set_document_type_contract_flag(doc_type_id, bool(data.get("is_offer_contract")))
    if not updated:
        abort(404)
    return jsonify(updated)


@crm_bp.route("/api/txn/document_types/reorder", methods=["POST"])
def txn_reorder_document_types():
    data = request.get_json(force=True)
    txn_type = data.get("transaction_type", "")
    ordered_ids = data.get("ordered_ids") or []
    if txn_type not in crm.TRANSACTION_TYPE_KEYS:
        return jsonify({"error": "Unknown or missing transaction type"}), 400
    if not isinstance(ordered_ids, list):
        return jsonify({"error": "ordered_ids must be a list"}), 400
    return jsonify(crm.reorder_document_types(txn_type, ordered_ids))


@crm_bp.route("/api/txn/document_types/<int:doc_type_id>/template", methods=["POST"])
def txn_upload_document_type_template(doc_type_id):
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"error": "No file uploaded"}), 400
    updated = crm.set_document_type_template(doc_type_id, file)
    if not updated:
        abort(404)
    return jsonify(updated)


@crm_bp.route("/api/txn/document_types/<int:doc_type_id>/template", methods=["DELETE"])
def txn_remove_document_type_template(doc_type_id):
    crm.remove_document_type_template(doc_type_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/txn/document_types/<int:doc_type_id>/template")
def txn_download_document_type_template(doc_type_id):
    doc_type = crm.get_document_type(doc_type_id)
    if not doc_type or not doc_type["template_filename"]:
        abort(404)
    return send_file(
        crm.TEMPLATES_DIR / doc_type["template_filename"],
        # Inline by default so the browser previews PDFs/images in place
        # instead of downloading -- ?download=1 (the Download button/link
        # in the preview modal) still forces a real Save As.
        as_attachment=bool(request.args.get("download")),
        download_name=doc_type["template_original_name"] or "template",
    )


@crm_bp.route("/api/txn/transactions")
def txn_list_transactions():
    folder = request.args.get("folder", "active")
    return jsonify(crm.list_transactions(folder=folder))


@crm_bp.route("/api/txn/transactions", methods=["POST"])
def txn_create_transaction():
    data = request.get_json(force=True)
    txn_type = data.get("transaction_type", "")
    title = (data.get("title") or "").strip()
    if txn_type not in crm.TRANSACTION_TYPE_KEYS:
        return jsonify({"error": "Unknown or missing transaction type"}), 400
    if not title:
        return jsonify({"error": "Title is required"}), 400
    # represented_as is no longer its own field -- it's derived 1:1 from
    # the transaction type itself (see build order #117).
    return jsonify(crm.create_transaction(txn_type, title))


@crm_bp.route("/api/txn/transactions/<int:txn_id>")
def txn_get_transaction(txn_id):
    txn = crm.get_transaction(txn_id)
    if not txn:
        abort(404)
    return jsonify(txn)


@crm_bp.route("/api/txn/transactions/<int:txn_id>", methods=["PUT"])
def txn_update_transaction(txn_id):
    data = request.get_json(force=True)
    title = (data.get("title") or "").strip()
    status = data.get("status", "")
    if not title:
        return jsonify({"error": "Title is required"}), 400
    if status not in crm.TRANSACTION_STATUSES:
        return jsonify({"error": "Invalid status"}), 400
    sale_price = data.get("sale_price")
    commission_rate = data.get("commission_rate")
    # represented_as is derived once at creation from the transaction type
    # (see build order #117) and never independently edited afterward --
    # `update_transaction()` always keeps whatever's already on the row.
    # closing_date follows the None-vs-empty-string convention documented
    # on update_transaction() itself: an absent key leaves it unchanged, an
    # explicit "" clears it (see build order #121).
    updated = crm.update_transaction(
        txn_id, title, status,
        sale_price=float(sale_price) if sale_price not in (None, "") else None,
        commission_rate=float(commission_rate) if commission_rate not in (None, "") else None,
        closing_date=data.get("closing_date"),
    )
    if not updated:
        abort(404)
    return jsonify(updated)


@crm_bp.route("/api/txn/transactions/<int:txn_id>", methods=["DELETE"])
def txn_delete_transaction(txn_id):
    crm.delete_transaction(txn_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/txn/transactions/<int:txn_id>/folder", methods=["POST"])
def txn_set_transaction_folder(txn_id):
    data = request.get_json(force=True)
    folder = data.get("folder", "")
    if folder not in crm.TRANSACTION_FOLDERS:
        return jsonify({"error": "Invalid folder"}), 400
    updated = crm.set_transaction_folder(txn_id, folder)
    if not updated:
        abort(404)
    return jsonify(updated)


@crm_bp.route("/api/txn/transaction_documents/<int:doc_id>/signed", methods=["POST"])
def txn_upload_signed(doc_id):
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"error": "No file uploaded"}), 400
    updated = crm.upload_signed_document(doc_id, file)
    if not updated:
        abort(404)
    return jsonify(updated)


@crm_bp.route("/api/txn/transaction_documents/<int:doc_id>/signed", methods=["DELETE"])
def txn_remove_signed(doc_id):
    updated = crm.remove_signed_document(doc_id)
    if not updated:
        abort(404)
    return jsonify(updated)


@crm_bp.route("/api/txn/transaction_documents/<int:doc_id>/signed")
def txn_download_signed(doc_id):
    row = crm.get_transaction_document(doc_id)
    if not row or not row["signed_filename"]:
        abort(404)
    return send_file(
        crm.SIGNED_DIR / row["signed_filename"],
        # Inline by default (in-app preview) -- ?download=1 forces a real
        # Save As, same convention as the other two file-serving routes.
        as_attachment=bool(request.args.get("download")),
        download_name=row["signed_original_name"] or "signed_document",
    )


# ===================== ShowingDay (GPS route optimization) =====================

@crm_bp.route("/api/crm/showing_days/ors_status")
def showing_ors_status():
    return jsonify(crm.get_ors_status())


@crm_bp.route("/api/crm/showing_days", methods=["GET"])
def showing_list_days():
    return jsonify(crm.list_showing_days(request.args.get("date") or None))


@crm_bp.route("/api/crm/showing_days", methods=["POST"])
def showing_create_day():
    data = request.get_json(force=True)
    date_str = (data.get("date") or "").strip()
    if not date_str:
        return jsonify({"error": "A date is required"}), 400
    day = crm.create_showing_day(
        date_str=date_str,
        lunch_enabled=bool(data.get("lunch_enabled", True)),
        lunch_start_time=(data.get("lunch_start_time") or "12:30").strip(),
        lunch_minutes=int(data.get("lunch_minutes") or 30),
    )
    return jsonify(day)


@crm_bp.route("/api/crm/showing_days/<int:day_id>", methods=["GET"])
def showing_get_day(day_id):
    day = crm.get_showing_day(day_id)
    if not day:
        abort(404)
    return jsonify(day)


@crm_bp.route("/api/crm/showing_days/<int:day_id>", methods=["PUT"])
def showing_update_day(day_id):
    data = request.get_json(force=True)
    day = crm.update_showing_day_settings(
        day_id,
        lunch_enabled=bool(data.get("lunch_enabled", True)),
        lunch_start_time=(data.get("lunch_start_time") or "12:30").strip(),
        lunch_minutes=int(data.get("lunch_minutes") or 30),
    )
    if not day:
        abort(404)
    return jsonify(day)


@crm_bp.route("/api/crm/showing_days/<int:day_id>", methods=["DELETE"])
def showing_delete_day(day_id):
    crm.delete_showing_day(day_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/crm/showing_days/<int:day_id>/stops", methods=["POST"])
def showing_add_stop(day_id):
    data = request.get_json(force=True)
    address = (data.get("address") or "").strip()
    if not address:
        return jsonify({"error": "An address is required"}), 400
    try:
        stop = crm.add_showing_stop(
            day_id, address,
            client_id=data.get("client_id") or None,
            visit_minutes=int(data.get("visit_minutes") or 30),
            notes=(data.get("notes") or "").strip(),
        )
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 502
    return jsonify(stop)


@crm_bp.route("/api/crm/showing_stops/<int:stop_id>", methods=["DELETE"])
def showing_remove_stop(stop_id):
    crm.remove_showing_stop(stop_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/crm/showing_days/<int:day_id>/optimize", methods=["POST"])
def showing_optimize(day_id):
    data = request.get_json(force=True)
    try:
        day = crm.optimize_showing_day(
            day_id,
            start_type=data.get("start_type"),
            start_address=data.get("start_address"),
            start_lat=data.get("start_lat"),
            start_lng=data.get("start_lng"),
        )
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 502
    return jsonify(day)


# ===================== EOS & Rocks =====================

@crm_bp.route("/api/crm/eos_rocks", methods=["GET"])
def eos_list_rocks():
    return jsonify(crm.get_eos_rocks())


@crm_bp.route("/api/crm/eos_rocks/<rock_key>", methods=["PUT"])
def eos_update_rock(rock_key):
    data = request.get_json(force=True)
    try:
        rock = crm.update_eos_rock(
            rock_key,
            title=(data.get("title") or "").strip(),
            description=(data.get("description") or "").strip(),
            start_date=(data.get("start_date") or "").strip() or None,
        )
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(rock)


# ===================== Carrier status from ARMOR (Dialer) =====================
# The snapshot itself arrives at hosted_app's /api/armor/sync (key-gated,
# sent by a scheduled Claude session). These routes are for the page.

@crm_bp.route("/api/crm/carrier_status", methods=["GET"])
def carrier_status_get():
    return jsonify(crm.get_carrier_status())


@crm_bp.route("/api/crm/carrier_status/key", methods=["GET"])
def carrier_status_key():
    return jsonify({"key": crm.get_armor_sync_key()})


@crm_bp.route("/api/crm/carrier_status/key/regenerate", methods=["POST"])
def carrier_status_key_regenerate():
    return jsonify({"key": crm.regenerate_armor_sync_key()})


# ===================== Whiteboard =====================

@crm_bp.route("/api/crm/whiteboard", methods=["GET"])
def whiteboard_list():
    return jsonify(crm.list_whiteboard_notes())


@crm_bp.route("/api/crm/whiteboard", methods=["POST"])
def whiteboard_add():
    data = request.get_json(force=True) or {}
    try:
        return jsonify(crm.add_whiteboard_note(
            data.get("text"), data.get("color") or "black", data.get("x"), data.get("y")))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@crm_bp.route("/api/crm/whiteboard/<int:note_id>", methods=["PUT"])
def whiteboard_update(note_id):
    data = request.get_json(force=True) or {}
    try:
        note = crm.update_whiteboard_note(
            note_id, text=data.get("text"), color=data.get("color"),
            x=data.get("x"), y=data.get("y"),
            done=(bool(data["done"]) if "done" in data and data["done"] is not None else None))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not note:
        abort(404)
    return jsonify(note)


@crm_bp.route("/api/crm/whiteboard/erase", methods=["POST"])
def whiteboard_erase():
    data = request.get_json(force=True) or {}
    ids = crm.erase_whiteboard_notes(data.get("whiteboard_ids"), done_only=bool(data.get("done_only")))
    return jsonify({"erased": ids})


@crm_bp.route("/api/crm/whiteboard/unerase", methods=["POST"])
def whiteboard_unerase():
    data = request.get_json(force=True) or {}
    return jsonify({"restored": crm.unerase_whiteboard_notes(data.get("whiteboard_ids"))})


# ===================== Year goals =====================

@crm_bp.route("/api/crm/year_goals", methods=["GET"])
def year_goals_list():
    return jsonify(crm.list_year_goals(request.args.get("year")))


@crm_bp.route("/api/crm/year_goals", methods=["POST"])
def year_goals_add():
    data = request.get_json(force=True) or {}
    try:
        return jsonify(crm.create_year_goal(
            data.get("year"), data.get("metric"), data.get("target"),
            title=data.get("title") or "", unit=data.get("unit") or "", progress=data.get("progress") or 0))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@crm_bp.route("/api/crm/year_goals/<int:goal_id>", methods=["PUT"])
def year_goals_update(goal_id):
    data = request.get_json(force=True) or {}
    try:
        goal = crm.update_year_goal(
            goal_id, title=data.get("title"), metric=data.get("metric"), target=data.get("target"),
            unit=data.get("unit"), progress=data.get("progress"))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not goal:
        abort(404)
    return jsonify(goal)


@crm_bp.route("/api/crm/year_goals/<int:goal_id>", methods=["DELETE"])
def year_goals_delete(goal_id):
    if not crm.delete_year_goal(goal_id):
        abort(404)
    return jsonify({"ok": True})


# ===================== Waterfall to-do =====================

@crm_bp.route("/api/crm/waterfall_items", methods=["GET"])
def waterfall_list():
    return jsonify(crm.list_waterfall_items())


@crm_bp.route("/api/crm/waterfall_items", methods=["POST"])
def waterfall_add():
    data = request.get_json(force=True)
    title = (data.get("title") or "").strip()
    if not title:
        return jsonify({"error": "Enter a step first"}), 400
    return jsonify(crm.add_waterfall_item(title))


@crm_bp.route("/api/crm/waterfall_items/<int:item_id>", methods=["PUT"])
def waterfall_update(item_id):
    data = request.get_json(force=True)
    title = (data.get("title") or "").strip()
    if not title:
        return jsonify({"error": "Enter a step first"}), 400
    updated = crm.update_waterfall_item(item_id, title)
    if not updated:
        abort(404)
    return jsonify(updated)


@crm_bp.route("/api/crm/waterfall_items/<int:item_id>", methods=["DELETE"])
def waterfall_delete(item_id):
    crm.delete_waterfall_item(item_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/crm/waterfall_items/<int:item_id>/complete", methods=["POST"])
def waterfall_complete(item_id):
    data = request.get_json(force=True)
    try:
        item = crm.set_waterfall_item_completed(item_id, bool(data.get("completed", True)))
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(item)


# ===================== Daily call goal =====================

@crm_bp.route("/api/crm/call_goal", methods=["GET"])
def call_goal_status():
    return jsonify(crm.get_call_goal_status())


@crm_bp.route("/api/crm/call_goal", methods=["PUT"])
def call_goal_update():
    data = request.get_json(force=True) or {}
    if "alerts_enabled" in data:
        crm.set_call_goal_alerts_enabled(bool(data.get("alerts_enabled")))
    if "goal" not in data:
        return jsonify(crm.get_call_goal_status())
    try:
        return jsonify(crm.set_daily_call_goal(data.get("goal")))
    except (RuntimeError, TypeError, ValueError) as e:
        return jsonify({"error": str(e) if isinstance(e, RuntimeError) else "Enter a number of calls."}), 400


@crm_bp.route("/api/crm/last_called_map", methods=["GET"])
def crm_last_called_map():
    return jsonify(crm.get_last_called_map())


@crm_bp.route("/api/crm/call_goal/year", methods=["GET"])
def call_goal_year():
    try:
        year = int(request.args.get("year"))
    except (TypeError, ValueError):
        return jsonify({"error": "year is required"}), 400
    return jsonify(crm.get_call_year(year))


@crm_bp.route("/api/crm/no_work_days", methods=["GET"])
def no_work_days_list():
    return jsonify(crm.list_no_work_days(request.args.get("start"), request.args.get("end")))


@crm_bp.route("/api/crm/no_work_days/<day>", methods=["PUT"])
def no_work_day_set(day):
    # JSON when there's no file (a day off, or a half day with a written
    # description); multipart when a proof file is attached.
    if request.files or request.form:
        data = request.form
    else:
        data = request.get_json(silent=True) or {}
    try:
        return jsonify(crm.set_no_work_day(day, data.get("label", ""), data.get("kind", "off"),
                                           request.files.get("file"),
                                           note=data.get("note") if "note" in data else None))
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 400


@crm_bp.route("/api/crm/no_work_days/<day>/proof", methods=["GET"])
def no_work_day_proof(day):
    found = crm.get_no_work_day_proof(day)
    if not found or not (crm.HALF_DAY_PROOF_DIR / found[0]).exists():
        abort(404)
    return send_file(
        crm.HALF_DAY_PROOF_DIR / found[0],
        as_attachment=bool(request.args.get("download")),
        download_name=found[1] or "proof",
    )


@crm_bp.route("/api/crm/no_work_days/<day>", methods=["DELETE"])
def no_work_day_remove(day):
    crm.remove_no_work_day(day)
    return jsonify({"ok": True})


@crm_bp.route("/api/crm/dialer_calls/<int:call_id>/outcome", methods=["PUT"])
def dialer_call_outcome(call_id):
    data = request.get_json(force=True) or {}
    try:
        result = crm.set_dialer_call_outcome(call_id, data.get("outcome"))
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 400
    if result is None:
        abort(404)
    return jsonify(result)


@crm_bp.route("/api/crm/scorecard", methods=["GET"])
def scorecard_get():
    try:
        sc = crm.get_weekly_scorecard(request.args.get("week"))
    except (RuntimeError, ValueError) as e:
        return jsonify({"error": str(e)}), 400
    return jsonify({"scorecard": sc, "history": crm.get_scorecard_history(8),
                    "targets": crm.get_scorecard_targets()})


@crm_bp.route("/api/crm/scorecard/targets", methods=["PUT"])
def scorecard_targets_update():
    data = request.get_json(force=True) or {}
    try:
        return jsonify({"targets": crm.set_scorecard_targets(data)})
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 400


@crm_bp.route("/api/crm/dialer_calls", methods=["POST"])
def dialer_call_log():
    data = request.get_json(force=True) or {}
    return jsonify(crm.log_dialer_call(data.get("name", ""), data.get("phone", ""), data.get("client_id")))


@crm_bp.route("/api/crm/dialer_calls/<int:call_id>", methods=["DELETE"])
def dialer_call_delete(call_id):
    if not crm.delete_dialer_call(call_id):
        abort(404)
    return jsonify({"ok": True, "goal": crm.get_call_goal_status()})


# ===================== Commission Tracker =====================

@crm_bp.route("/api/crm/commission_settings", methods=["GET"])
def commission_get_settings():
    return jsonify(crm.get_commission_settings())


@crm_bp.route("/api/crm/commission_settings", methods=["PUT"])
def commission_update_settings():
    data = request.get_json(force=True)
    if "default_split_pct" in data:
        crm.set_commission_default_split(float(data["default_split_pct"]))
    if "current_brokerage" in data:
        crm.set_commission_current_brokerage((data["current_brokerage"] or "").strip())
    return jsonify(crm.get_commission_settings())


@crm_bp.route("/api/crm/commission_entries", methods=["GET"])
def commission_list():
    sort = request.args.get("sort", "date_desc")
    limit = int(request.args.get("limit", 20))
    offset = int(request.args.get("offset", 0))
    year = request.args.get("year") or None
    return jsonify(crm.list_commission_entries(sort=sort, limit=limit, offset=offset, year=year))


@crm_bp.route("/api/crm/commission_entries/<int:entry_id>", methods=["GET"])
def commission_get(entry_id):
    entry = crm.get_commission_entry(entry_id)
    if not entry:
        abort(404)
    return jsonify(entry)


@crm_bp.route("/api/crm/commission_entries", methods=["POST"])
def commission_create():
    # multipart/form-data (not JSON) since this can include a file upload,
    # same shape as the Transaction Manager's signed-document upload route.
    title = (request.form.get("title") or "").strip()
    if not title:
        return jsonify({"error": "Title is required"}), 400
    # Closing sale/rent amount, commission amount, and closing date are all
    # mandatory (Mario: "this is how it knows oldest or earliest," plus his
    # explicit ask for both the sale price AND the commission split to be
    # tracked separately) -- unlike the auto-added-on-close path (which
    # deliberately allows $0 for a transaction closed with no price set), a
    # MANUAL entry has no such excuse not to have real numbers.
    sale_price_raw = (request.form.get("sale_price") or "").strip()
    if not sale_price_raw:
        return jsonify({"error": "Closing sale amount is required"}), 400
    try:
        sale_price = float(sale_price_raw)
    except ValueError:
        return jsonify({"error": "Invalid closing sale amount"}), 400
    amount_raw = (request.form.get("amount") or "").strip()
    if not amount_raw:
        return jsonify({"error": "Commission amount is required"}), 400
    try:
        amount = float(amount_raw)
    except ValueError:
        return jsonify({"error": "Invalid amount"}), 400
    closed_date = (request.form.get("closed_date") or "").strip()
    if not closed_date:
        return jsonify({"error": "Closing date is required"}), 400
    split_pct = request.form.get("split_pct")
    entry = crm.create_commission_entry(
        title=title,
        description=(request.form.get("description") or "").strip(),
        amount=amount,
        sale_price=sale_price,
        split_pct=float(split_pct) if split_pct not in (None, "") else None,
        closed_date=closed_date,
        brokerage=(request.form.get("brokerage") or "").strip() or None,
        seller_names=(request.form.get("seller_names") or "").strip() or None,
        buyers_agent=(request.form.get("buyers_agent") or "").strip() or None,
        co_listing_agent=(request.form.get("co_listing_agent") or "").strip() or None,
        deal_type=(request.form.get("deal_type") or "sale").strip(),
        represented_as=(request.form.get("represented_as") or "seller").strip(),
        file_storage=request.files.get("file"),
    )
    return jsonify(entry)


@crm_bp.route("/api/crm/commission_entries/<int:entry_id>", methods=["PUT"])
def commission_update(entry_id):
    data = request.get_json(force=True)
    # seller_names/buyers_agent/co_listing_agent are sent as "" (not
    # omitted) when Mario clears one in the edit modal -- update_commission_entry()
    # treats an explicit "" as "clear this field" and None (key genuinely
    # absent) as "leave unchanged", so pass through .strip() results
    # directly rather than collapsing "" to None here.
    updated = crm.update_commission_entry(
        entry_id,
        title=(data.get("title") or "").strip() or None,
        description=data.get("description"),
        amount=float(data["amount"]) if data.get("amount") not in (None, "") else None,
        sale_price=float(data["sale_price"]) if data.get("sale_price") not in (None, "") else None,
        split_pct=float(data["split_pct"]) if data.get("split_pct") not in (None, "") else None,
        closed_date=(data.get("closed_date") or "").strip() or None,
        brokerage=(data.get("brokerage") or "").strip() or None,
        seller_names=data["seller_names"].strip() if "seller_names" in data else None,
        buyers_agent=data["buyers_agent"].strip() if "buyers_agent" in data else None,
        co_listing_agent=data["co_listing_agent"].strip() if "co_listing_agent" in data else None,
        deal_type=data.get("deal_type"),
        represented_as=data.get("represented_as"),
    )
    if not updated:
        abort(404)
    return jsonify(updated)


@crm_bp.route("/api/crm/commission_entries/<int:entry_id>", methods=["DELETE"])
def commission_delete(entry_id):
    crm.delete_commission_entry(entry_id)
    return jsonify({"ok": True})


@crm_bp.route("/api/crm/commission_entries/<int:entry_id>/file", methods=["POST"])
def commission_upload_file(entry_id):
    file = request.files.get("file")
    if not file or not file.filename:
        return jsonify({"error": "No file uploaded"}), 400
    updated = crm.set_commission_entry_file(entry_id, file)
    if not updated:
        abort(404)
    return jsonify(updated)


@crm_bp.route("/api/crm/commission_entries/<int:entry_id>/file", methods=["DELETE"])
def commission_remove_file(entry_id):
    updated = crm.remove_commission_entry_file(entry_id)
    if not updated:
        abort(404)
    return jsonify(updated)


@crm_bp.route("/api/crm/commission_entries/<int:entry_id>/file")
def commission_download_file(entry_id):
    entry = crm.get_commission_entry(entry_id)
    if not entry or not entry.get("file_filename"):
        abort(404)
    return send_file(
        crm.COMMISSION_FILES_DIR / entry["file_filename"],
        # Inline by default (in-app preview) -- ?download=1 forces a real
        # Save As, same convention as the other two file-serving routes.
        as_attachment=bool(request.args.get("download")),
        download_name=entry.get("file_original_name") or "attachment",
    )


# --- Transactions-tab Chessboard (build order #175) ---

@crm_bp.route("/api/crm/chess", methods=["GET"])
def crm_chessboard():
    return jsonify(crm.get_chessboard())


@crm_bp.route("/api/crm/chess/pieces", methods=["POST"])
def crm_chess_create():
    data = request.get_json(force=True) or {}
    try:
        piece = crm.create_chess_piece(
            data.get("client_id"), data.get("piece_type"), data.get("file"), data.get("rank"), data.get("note", "")
        )
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(piece)


def _chess_action(fn, piece_id, *args):
    try:
        piece = fn(piece_id, *args)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not piece:
        abort(404)
    return jsonify(piece)


@crm_bp.route("/api/crm/chess/pieces/<int:piece_id>", methods=["GET"])
def crm_chess_get(piece_id):
    piece = crm.get_chess_piece(piece_id)
    if not piece:
        abort(404)
    return jsonify(piece)


@crm_bp.route("/api/crm/chess/pieces/<int:piece_id>/advance", methods=["POST"])
def crm_chess_advance(piece_id):
    data = request.get_json(silent=True) or {}
    return _chess_action(crm.advance_chess_piece, piece_id, data.get("note", ""))


@crm_bp.route("/api/crm/chess/pieces/<int:piece_id>/back", methods=["POST"])
def crm_chess_back(piece_id):
    data = request.get_json(silent=True) or {}
    return _chess_action(crm.move_chess_piece_back, piece_id, bool(data.get("undo")))


@crm_bp.route("/api/crm/chess/pieces/<int:piece_id>/promote", methods=["POST"])
def crm_chess_promote(piece_id):
    data = request.get_json(silent=True) or {}
    return _chess_action(crm.promote_chess_piece, piece_id, data.get("note", ""))


@crm_bp.route("/api/crm/chess/pieces/<int:piece_id>/capture", methods=["POST"])
def crm_chess_capture(piece_id):
    data = request.get_json(silent=True) or {}
    return _chess_action(crm.capture_chess_piece, piece_id, data.get("note", ""))


@crm_bp.route("/api/crm/chess/pieces/<int:piece_id>/restore", methods=["POST"])
def crm_chess_restore(piece_id):
    return _chess_action(crm.restore_chess_piece, piece_id)


@crm_bp.route("/api/crm/chess/pieces/<int:piece_id>", methods=["DELETE"])
def crm_chess_remove(piece_id):
    data = request.get_json(silent=True) or {}
    if not crm.remove_chess_piece(piece_id, data.get("note", "")):
        abort(404)
    return jsonify({"ok": True})


# ---- Zillow property lookup (build orders #197/#245) ----
# Zillow's own search box turns a typed address into the house's Zillow id
# (zpid) through a public suggestion feed, then opens /homedetails/<zpid>_zpid/.
# The logic lives in zillow_lookup.py, shared with the desktop's own
# /api/zillow_zpid_local route (which runs on Mario's PC and is tried first).
from zillow_lookup import pick_suggestion as zillow_zpid_from_suggestions  # noqa: E402


@crm_bp.route("/api/crm/zillow_zpid", methods=["GET"])
def zillow_zpid():
    import zillow_lookup
    return jsonify(zillow_lookup.lookup_zpid(request.args.get("q") or ""))
