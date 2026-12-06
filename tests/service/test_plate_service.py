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
            access_level="full"
        )

        # Verify insert_into_table was called with correct arguments
        mock_insert.assert_called_once_with(
            config,
            columns="plate_id, vehicle_brand, vehicle_model, vehicle_owner, number, enabled, access_level, created_at, updated_at",
            values=[
                "12345678-1234-5678-1234-567812345678",
                "Toyota",
                "Camry",
                "John Doe",
                "ABC123",
                1,
                "full",
                mock_now,
                mock_now,
            ],
            table="plates"
        )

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
            where="plate_id = 'test-id'",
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

    def test_plate_function(self):
        from modules.services.plates_service import plate

        config = type("Config", (), {"plates_table_name": "custom_plates"})()

        result = plate(config)

        assert result == "custom_plates"
