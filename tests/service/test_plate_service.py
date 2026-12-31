import uuid
from datetime import datetime
from unittest.mock import patch


class TestPlatesService:

    @patch("modules.services.plates_service.insert_into_table")
    @patch("modules.services.plates_service.uuid.uuid4")
    @patch("modules.services.plates_service.datetime")
    def test_create_plate(self, mock_datetime, mock_uuid, mock_insert):
        from modules.services.plates_service import create_plate

        # Setup mocks
        mock_uuid.return_value = uuid.UUID("12345678-1234-5678-1234-567812345678")
        mock_now = datetime(2023, 1, 1, 12, 0, 0)
        mock_datetime.now.return_value = mock_now

        config = type("Config", (), {"plates_table_name": "plates"})()

        # Call function
        create_plate(
            config,
            vehicle_brand="Toyota",
            vehicle_model="Camry",
            vehicle_owner="John Doe",
            plate_number="ABC123",
            enabled=1,
        )

        # Verify insert_into_table was called with correct arguments
        mock_insert.assert_called_once_with(
            config,
            columns="plate_id, vehicle_brand, vehicle_model, vehicle_owner, number, enabled, is_guest, expires_at, created_at, updated_at",
            values=[
                "12345678-1234-5678-1234-567812345678",
                "Toyota",
                "Camry",
                "John Doe",
                "ABC123",
                1,
                0,
                None,
                mock_now,
                mock_now,
            ],
            table="plates"
        )

    @patch("modules.services.plates_service.insert_into_table")
    @patch("modules.services.plates_service.datetime")
    def test_create_guest_plate_defaults_to_config_expiry(self, mock_datetime, mock_insert):
        from modules.services.plates_service import create_plate

        mock_now = datetime(2023, 1, 1, 12, 0, 0)
        mock_datetime.now.return_value = mock_now
        config = type("Config", (), {"plates_table_name": "plates", "guest_plate_expiry_hours": 24})()

        create_plate(
            config,
            vehicle_brand="Toyota",
            vehicle_model="Camry",
            vehicle_owner="Guest",
            plate_number="GUEST1",
            is_guest="1",
        )

        _, kwargs = mock_insert.call_args
        values = kwargs["values"]
        assert values[6] == 1
        assert values[7] == "2023-01-02 12:00:00.000000"

    @patch("modules.services.plates_service.insert_into_table")
    @patch("modules.services.plates_service.datetime")
    def test_create_guest_plate_custom_expiry_hours(self, mock_datetime, mock_insert):
        from modules.services.plates_service import create_plate

        mock_now = datetime(2023, 1, 1, 12, 0, 0)
        mock_datetime.now.return_value = mock_now
        config = type("Config", (), {"plates_table_name": "plates", "guest_plate_expiry_hours": 24})()

        create_plate(
            config,
            vehicle_brand="Toyota",
            vehicle_model="Camry",
            vehicle_owner="Guest",
            plate_number="GUEST2",
            is_guest=1,
            guest_expiry_hours=6,
        )

        _, kwargs = mock_insert.call_args
        assert kwargs["values"][7] == "2023-01-01 18:00:00.000000"

    @patch("modules.services.plates_service.update_table")
    @patch("modules.services.plates_service.get_plates")
    @patch("modules.services.plates_service.datetime")
    def test_update_plate_success(self, mock_datetime, mock_get_plates, mock_update):
        from modules.services.plates_service import update_plate

        # Setup mocks
        mock_now = datetime(2023, 1, 1, 12, 0, 0)
        mock_datetime.now.return_value = mock_now

        existing_plate = {"plate_id": "test-id", "vehicle_brand": "Toyota"}
        updated_plate = {"plate_id": "test-id", "vehicle_brand": "Honda"}
        mock_get_plates.side_effect = [existing_plate, updated_plate]

        config = type("Config", (), {"plates_table_name": "plates"})()

        # Call function
        result = update_plate(
            config,
            plate_id="test-id",
            vehicle_brand="Honda",
            enabled=1
        )

        assert result == updated_plate
        # Verify update_table was called
        mock_update.assert_called_once_with(
            config,
            set_clause="vehicle_brand = ?, enabled = ?, updated_at = ?",
            where="plate_id = ?",
            params=["Honda", 1, mock_now, "test-id"],
            table="plates"
        )
        assert result == updated_plate

    @patch("modules.services.plates_service.get_plates")
    def test_update_plate_not_found(self, mock_get_plates):
        from modules.services.plates_service import update_plate

        mock_get_plates.return_value = None
        config = type("Config", (), {"plates_table_name": "plates"})()

        result = update_plate(config, plate_id="non-existent", vehicle_brand="Honda")

        assert result is None

    @patch("modules.services.plates_service.update_table")
    @patch("modules.services.plates_service.get_plates")
    def test_update_plate_no_changes(self, mock_get_plates, mock_update):
        from modules.services.plates_service import update_plate

        existing_plate = {"plate_id": "test-id", "vehicle_brand": "Toyota"}
        mock_get_plates.return_value = existing_plate
        config = type("Config", (), {"plates_table_name": "plates"})()

        result = update_plate(config, plate_id="test-id")

        assert mock_update.call_count == 1
        assert result == existing_plate

    @patch("modules.services.plates_service.select_from_table_dict")
    def test_get_plates_by_id(self, mock_select):
        from modules.services.plates_service import get_plates

        expected_plate = {"plate_id": "test-id", "vehicle_brand": "Toyota"}
        mock_select.return_value = expected_plate

        config = type("Config", (), {"plates_table_name": "plates"})()

        result = get_plates(config, plate_id="test-id")

        mock_select.assert_called_once_with(
            config,
            where="plate_id = ?",
            params=("test-id",),
            table="plates"
        )
        assert result == expected_plate

    @patch("modules.services.plates_service.select_from_table_dict")
    def test_get_plates_all(self, mock_select):
        from modules.services.plates_service import get_plates

        expected_plates = [
            {"plate_id": "id1", "vehicle_brand": "Toyota"},
            {"plate_id": "id2", "vehicle_brand": "Honda"}
        ]
        mock_select.return_value = expected_plates

        config = type("Config", (), {"plates_table_name": "plates"})()

        result = get_plates(config)

        mock_select.assert_called_once_with(
            config,
            table="plates",
            return_list=True
        )
        assert result == expected_plates

    @patch("modules.services.plates_service.select_from_table_dict")
    def test_get_plates_empty(self, mock_select):
        from modules.services.plates_service import get_plates

        mock_select.return_value = None
        config = type("Config", (), {"plates_table_name": "plates"})()

        result = get_plates(config)

        assert result == []

    @patch("modules.services.plates_service.delete_from_table")
    def test_delete_plate(self, mock_delete):
        from modules.services.plates_service import delete_plate

        config = type("Config", (), {"plates_table_name": "plates"})()

        delete_plate(config, plate_id="test-id")

        mock_delete.assert_called_once_with(
            config,
            where="plate_id = ?",
            params=("test-id",),
            table="plates"
        )

    @patch("modules.services.plates_service.delete_plate")
    @patch("modules.services.plates_service.update_plate")
    @patch("modules.services.plates_service.get_plates")
    def test_expire_guest_plates_disabled(self, mock_get_plates, mock_update, mock_delete):
        from modules.services.plates_service import expire_guest_plates

        now = datetime(2023, 1, 2, 12, 0, 0)
        mock_get_plates.return_value = [
            {"plate_id": "p1", "number": "GUEST1", "enabled": 1, "is_guest": 1,
             "expires_at": "2023-01-02 11:59:59.000000"},
            {"plate_id": "p2", "number": "FUTURE", "enabled": 1, "is_guest": 1,
             "expires_at": "2023-01-03 12:00:00.000000"},
            {"plate_id": "p3", "number": "REGULAR", "enabled": 1, "is_guest": 0,
             "expires_at": None},
            {"plate_id": "p4", "number": "ALREADYOFF", "enabled": 0, "is_guest": 1,
             "expires_at": "2023-01-01 12:00:00.000000"},
        ]
        config = type("Config", (), {"guest_plate_expiry_action": "disable"})()

        result = expire_guest_plates(config, now=now)

        assert result == ["p1"]
        mock_update.assert_called_once_with(config, "p1", enabled=0)
        mock_delete.assert_not_called()

    @patch("modules.services.plates_service.delete_plate")
    @patch("modules.services.plates_service.update_plate")
    @patch("modules.services.plates_service.get_plates")
    def test_expire_guest_plates_deleted(self, mock_get_plates, mock_update, mock_delete):
        from modules.services.plates_service import expire_guest_plates

        now = datetime(2023, 1, 2, 12, 0, 0)
        mock_get_plates.return_value = [
            {"plate_id": "p1", "number": "GUEST1", "enabled": 1, "is_guest": 1,
             "expires_at": "2023-01-02 11:00:00"},
        ]
        config = type("Config", (), {"guest_plate_expiry_action": "delete"})()

        result = expire_guest_plates(config, now=now)

        assert result == ["p1"]
        mock_delete.assert_called_once_with(config, "p1")
        mock_update.assert_not_called()

    @patch("modules.services.plates_service.update_plate")
    @patch("modules.services.plates_service.get_plates")
    def test_expire_guest_plates_nothing_expired(self, mock_get_plates, mock_update):
        from modules.services.plates_service import expire_guest_plates

        mock_get_plates.return_value = [
            {"plate_id": "p1", "number": "GUEST1", "enabled": 1, "is_guest": 1,
             "expires_at": "2099-01-01 00:00:00.000000"},
        ]
        config = type("Config", (), {"guest_plate_expiry_action": "disable"})()

        assert expire_guest_plates(config) == []
        mock_update.assert_not_called()


    @patch("modules.services.plates_service.update_table")
    @patch("modules.services.plates_service.get_plates")
    def test_update_plate_clears_expires_for_non_guest(self, mock_get_plates, mock_update):
        from modules.services.plates_service import update_plate
        mock_get_plates.side_effect = [
            {"plate_id": "p1", "is_guest": 1, "expires_at": "2099-01-01 00:00:00.000000"},
            {"plate_id": "p1", "is_guest": 0, "expires_at": None},
        ]
        config = type("Config", (), {"plates_table_name": "plates"})()
        update_plate(config, "p1", is_guest=0, clear_expires_at=True)
        kwargs = mock_update.call_args.kwargs
        assert "expires_at = NULL" in kwargs["set_clause"]
