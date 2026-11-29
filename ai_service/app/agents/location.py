from io import BytesIO
from math import asin, cos, radians, sin, sqrt

from PIL import ExifTags, Image, UnidentifiedImageError

from app.llm import LocationModel
from app.schemas import LocationAssessment, LocationModelOutput, ReportForRouting

_GPS_INFO_TAG = ExifTags.IFD.GPSInfo


def _dms_to_degrees(value: object) -> float:
    parts = [float(part) for part in value]  # type: ignore[arg-type]
    return parts[0] + parts[1] / 60 + parts[2] / 3600


def extract_exif_gps(image_data: bytes) -> tuple[float, float] | None:
    try:
        with Image.open(BytesIO(image_data)) as image:
            gps = image.getexif().get_ifd(_GPS_INFO_TAG)
    except (OSError, UnidentifiedImageError, ValueError):
        return None

    latitude = gps.get(2)
    latitude_ref = gps.get(1)
    longitude = gps.get(4)
    longitude_ref = gps.get(3)
    if not latitude or not latitude_ref or not longitude or not longitude_ref:
        return None

    try:
        latitude_value = _dms_to_degrees(latitude)
        longitude_value = _dms_to_degrees(longitude)
    except (TypeError, ValueError, ZeroDivisionError):
        return None

    if str(latitude_ref).upper() == "S":
        latitude_value *= -1
    if str(longitude_ref).upper() == "W":
        longitude_value *= -1
    if not (-90 <= latitude_value <= 90 and -180 <= longitude_value <= 180):
        return None
    return latitude_value, longitude_value


def distance_meters(
    first_latitude: float,
    first_longitude: float,
    second_latitude: float,
    second_longitude: float,
) -> float:
    earth_radius_meters = 6_371_000
    latitude_delta = radians(second_latitude - first_latitude)
    longitude_delta = radians(second_longitude - first_longitude)
    haversine = (
        sin(latitude_delta / 2) ** 2
        + cos(radians(first_latitude))
        * cos(radians(second_latitude))
        * sin(longitude_delta / 2) ** 2
    )
    return 2 * earth_radius_meters * asin(sqrt(min(1.0, max(0.0, haversine))))


class LocationAgent:
    def __init__(
        self,
        mismatch_threshold_meters: float,
        model: LocationModel | None = None,
    ) -> None:
        self._mismatch_threshold_meters = mismatch_threshold_meters
        self._model = model

    def assess(
        self,
        report: ReportForRouting,
        image_data: list[bytes],
    ) -> LocationAssessment:
        exif_position = next(
            (position for data in image_data if (position := extract_exif_gps(data))),
            None,
        )
        submitted_position = self._valid_position(
            report.latitude,
            report.longitude,
        )

        if exif_position is None:
            image_result = (
                self._model.extract(report, image_data)
                if self._model and image_data
                else None
            )
            image_location = (
                image_result.location_text.strip() or None
                if image_result
                else None
            )
            image_position = self._valid_position(
                self._parse_coordinate(image_result.latitude)
                if image_result
                else None,
                self._parse_coordinate(image_result.longitude)
                if image_result
                else None,
            )
            if image_position:
                if submitted_position:
                    mismatch_meters = distance_meters(
                        submitted_position[0],
                        submitted_position[1],
                        image_position[0],
                        image_position[1],
                    )
                    if mismatch_meters > self._mismatch_threshold_meters:
                        return LocationAssessment(
                            latitude=submitted_position[0],
                            longitude=submitted_position[1],
                            location=image_location,
                            mismatch=True,
                            mismatch_meters=mismatch_meters,
                            confidence=0.35,
                            flags=["image_text_mismatch"],
                        )
                return LocationAssessment(
                    latitude=image_position[0],
                    longitude=image_position[1],
                    location=image_location,
                    confidence=min(image_result.confidence, 0.65),
                    flags=["image_text_coordinates_unverified"],
                )
            if image_location:
                return LocationAssessment(
                    latitude=submitted_position[0] if submitted_position else None,
                    longitude=submitted_position[1] if submitted_position else None,
                    location=image_location,
                    confidence=min(image_result.confidence, 0.5),
                    flags=["image_text_location_only"],
                )
            return LocationAssessment(
                latitude=submitted_position[0] if submitted_position else None,
                longitude=submitted_position[1] if submitted_position else None,
                confidence=0.45 if submitted_position else 0.1,
                flags=["exif_missing"] if submitted_position else ["location_missing"],
            )

        if submitted_position is None:
            return LocationAssessment(
                latitude=exif_position[0],
                longitude=exif_position[1],
                location=self._gps_location_text(exif_position),
                exif_present=True,
                confidence=0.65,
                flags=["submitted_location_missing"],
            )

        mismatch_meters = distance_meters(
            submitted_position[0],
            submitted_position[1],
            exif_position[0],
            exif_position[1],
        )
        if mismatch_meters > self._mismatch_threshold_meters:
            return LocationAssessment(
                latitude=submitted_position[0],
                longitude=submitted_position[1],
                exif_present=True,
                mismatch=True,
                mismatch_meters=mismatch_meters,
                confidence=0.35,
                flags=["exif_mismatch"],
            )

        return LocationAssessment(
            latitude=exif_position[0],
            longitude=exif_position[1],
            location=self._gps_location_text(exif_position),
            exif_present=True,
            mismatch_meters=mismatch_meters,
            confidence=0.9,
        )

    @staticmethod
    def _gps_location_text(position: tuple[float, float]) -> str:
        return f"GPS coordinates: {position[0]:.6f}, {position[1]:.6f}"

    @staticmethod
    def _parse_coordinate(value: str) -> float | None:
        try:
            return float(value.strip())
        except ValueError:
            return None

    @staticmethod
    def _valid_position(
        latitude: float | None,
        longitude: float | None,
    ) -> tuple[float, float] | None:
        if latitude is None or longitude is None:
            return None
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            return None
        return latitude, longitude
