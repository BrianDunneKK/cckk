# To Do
# - History not working correctly when there are multiple hands
# - Populate score for HandLanmarkerResult and GestureRecognizerResult
# - Two different ways to record sides

import os

os.environ["GLOG_minloglevel"] = "2"
os.environ["TF_CPP_MIN_LOG_LEVEL"] = "2"

from pathlib import Path

MODULE_FILE = Path(__file__).resolve()
MODULE_DIR = MODULE_FILE.parent

from typing import Any
import string
from collections import deque
import cv2
import numpy as np
import mediapipe as mp
from mediapipe.tasks import python as mpt_python
from mediapipe.tasks.python import vision
from dataclasses import dataclass


@dataclass
class cckkPosition:
    x: float
    y: float
    z: float

    def scale_to(self, scale_to: list[int]) -> "cckkPosition":
        if len(scale_to) == 2:
            scale_to.append(1)
        if len(scale_to) >= 3:
            xpos = (
                (self.x * scale_to[0])
                if scale_to[0] > 0
                else ((1.0 - self.x) * -scale_to[0])
            )
            ypos = (
                (self.y * scale_to[1])
                if scale_to[1] > 0
                else ((1.0 - self.y) * -scale_to[1])
            )
            zpos = (
                (self.z * scale_to[2])
                if scale_to[2] > 0
                else ((1.0 - self.z) * -scale_to[2])
            )
            return cckkPosition(x=xpos, y=ypos, z=zpos)
        return self

    @staticmethod
    def scale_xy(
        pos_xy: tuple[float, float],
        scale_to: tuple[int, int],
        mirror: bool = True,
        pos_min: tuple[float, float] = (0.0, 0.0),
        pos_max: tuple[float, float] = (1.0, 1.0),
    ) -> tuple[int, int]:
        x = pos_xy[0] if not mirror else (1.0 - pos_xy[0])
        if (
            len(pos_xy) >= 2
            and len(scale_to) >= 2
            and len(pos_min) >= 2
            and len(pos_max) >= 2
        ):
            xpos = ((x - pos_min[0]) / (pos_max[0] - pos_min[0])) * scale_to[0]
            ypos = ((pos_xy[1] - pos_min[1]) / (pos_max[1] - pos_min[1])) * scale_to[1]
            return (int(xpos), int(ypos))
        return pos_xy


class cckkVector2D:
    def __init__(self, pos0: tuple[float, float], pos1: tuple[float, float]):
        self.x0: float = pos0[0]
        self.y0: float = pos0[1]
        self.x1: float = pos1[0]
        self.y1: float = pos1[1]

    @property
    def length(self) -> float:
        return ((self.x1 - self.x0) ** 2 + (self.y1 - self.y0) ** 2) ** 0.5

    @property
    def angle(self) -> float:
        return np.arctan2(self.y1 - self.y0, self.x1 - self.x0) * 180.0 / np.pi

    def angle_round(self, round_to:int=45) -> int:
        return int(round(self.angle / round_to) * round_to)

class cckkAngle2D:
    def __init__(self, pos0: tuple[float, float], pos1: tuple[float, float], pos2: tuple[float, float]):
        self.x0: float = pos0[0]
        self.y0: float = pos0[1]
        self.x1: float = pos1[0]
        self.y1: float = pos1[1]
        self.x2: float = pos2[0]
        self.y2: float = pos2[1]
        self.vector1 = cckkVector2D(pos0=pos0, pos1=pos1)
        self.vector2 = cckkVector2D(pos0=pos1, pos1=pos2)

    @property
    def angle(self) -> float:
        # Calculate the angle between the two vectors using the dot product
        dot_product = (
            (self.vector1.x1 - self.vector1.x0) * (self.vector2.x1 - self.vector2.x0)
            + (self.vector1.y1 - self.vector1.y0) * (self.vector2.y1 - self.vector2.y0)
        )
        magnitude1 = self.vector1.length
        magnitude2 = self.vector2.length
        if magnitude1 == 0 or magnitude2 == 0:
            return 0.0
        cos_angle = dot_product / (magnitude1 * magnitude2)
        # Clamp the value to avoid numerical issues
        cos_angle = max(-1.0, min(1.0, cos_angle))
        angle_rad = np.arccos(cos_angle)
        return np.degrees(angle_rad)

    def angle_round(self, round_to:int=45) -> int:
        return int(round(self.angle / round_to) * round_to)


class cckkObject:  # Recognided object
    def __init__(self, name: str = "Object"):
        self._name = name
        self._score = 0.0
        self._attributes: dict[str, str] = {}
        self._positions: list[cckkPosition] = []

    def get(self, key: str) -> str:
        if key in self._attributes:
            return self._attributes[key]
        else:
            return ""


class cckkEdgeAIResult:
    def __init__(self, name: str = "Result of Edge AI task"):
        self._name = name
        self._raw_result = None
        self._scale_to: list[int] = []
        self._objects: list[cckkObject] = []
        self._hx_max_len = 10
        self._hx_results: deque[list[cckkObject]] = deque(maxlen=self._hx_max_len)
        self.clear()

    @property
    def name(self) -> str:
        return self._name

    @property
    def history(self) -> int:
        return self._hx_max_len

    @history.setter
    def history(self, value: int):
        if value > 0:
            self._hx_max_len = value
            self._hx_results = deque(maxlen=self._hx_max_len)

    @property
    def scale_to(self) -> list[int]:
        if len(self._scale_to) == 0:
            return [1, 1, 1]
        return self._scale_to

    @scale_to.setter
    def scale_to(self, value: list[int]):
        if isinstance(value, list) and len(value) == 2:
            value.append(1)
        self._scale_to = value

    @property
    def success(self) -> bool:
        return self.num_objects() > 0  # At least one object detected

    def get_obj_attribute(self, obj_idx: int = 0, attr: str = "") -> str:
        if obj_idx >= 0 and obj_idx < len(self._objects) and len(self._objects) > 0:
            return self._objects[obj_idx].get(attr)
        else:
            return ""

    def clear(self) -> None:
        self._objects: list[cckkObject] = []

        # Label and score for each object
        self._scores = []

    def populate(self, raw_result: Any, clear_first: bool = True) -> None:
        # Populate the result labels, objects, landmarks and any other info in the result
        if clear_first:
            self.clear()

    def score(self, obj_idx: int = 0) -> float:
        if obj_idx >= 0 and obj_idx < len(self._scores) and len(self._scores) > 0:
            return self._scores[obj_idx]
        else:
            return 0

    def num_hx_results(self) -> int:
        if self._hx_results is None:
            return 0
        return len(self._hx_results)

    def num_objects(self) -> int:
        return len(self._objects)

    def num_landmarks(self, obj_idx: int = 0) -> int:
        if obj_idx >= 0 and obj_idx < self.num_objects() and self.num_objects() > 0:
            return len(self._objects[obj_idx]._positions)
        return 0

    def num_polylines(self, obj_idx: int = 0) -> int:
        return 0

    def descriptions(self, obj_idx: int = 0) -> dict[str, str]:
        desc: dict[str, str] = {}
        return desc

    def landmark(
        self, obj_idx: int = 0, lm_idx: int = 0, scale_to: list[int] = []
    ) -> cckkPosition | None:
        if obj_idx >= 0 and obj_idx < self.num_objects() and self.num_objects() > 0:
            points = self._objects[obj_idx]._positions
            if lm_idx >= 0 and lm_idx < len(points) and len(points) > 0:
                # Create a new object so that the result is not modified
                return points[lm_idx].scale_to(
                    scale_to=(scale_to if len(scale_to) >= 2 else self.scale_to)
                )
        return None

    def pos_xyz(
        self, obj_idx: int = 0, lm_idx: int = 0, scale_to: list[int] = []
    ) -> tuple[int, int, int]:
        pos = self.landmark(obj_idx=obj_idx, lm_idx=lm_idx, scale_to=scale_to)
        if pos is None:
            return (0, 0, 0)
        return (int(pos.x), int(pos.y), int(pos.z))

    def pos_xyz_raw(
        self, obj_idx: int = 0, lm_idx: int = 0
    ) -> tuple[float, float, float]:
        pos = self.landmark(obj_idx=obj_idx, lm_idx=lm_idx, scale_to=[1, 1, 1])
        if pos is None:
            return (0.0, 0.0, 0.0)
        return (pos.x, pos.y, pos.z)

    def pos_xy(
        self, obj_idx: int = 0, lm_idx: int = 0, scale_to: list[int] = []
    ) -> tuple[int, int]:
        pos = self.pos_xyz(obj_idx=obj_idx, lm_idx=lm_idx, scale_to=scale_to)
        return (pos[0], pos[1])

    def pos_xy_raw(self, obj_idx: int = 0, lm_idx: int = 0) -> tuple[float, float]:
        pos = self.pos_xyz_raw(obj_idx=obj_idx, lm_idx=lm_idx)
        return (pos[0], pos[1])

    def pos_xy_all(self, obj_idx: int = 0) -> list[tuple[float, float]]:
        all_lm: list[tuple[float, float]] = []
        for l in range(self.num_landmarks(obj_idx=obj_idx)):
            all_lm.append(self.pos_xy_raw(obj_idx=obj_idx, lm_idx=l))
        return all_lm

    def landmark_vector(
        self, obj0_idx: int = 0, lm0_idx: int = 0, obj1_idx: int = 0, lm1_idx: int = 0
    ) -> cckkVector2D:
        pos0 = self.landmark(obj_idx=obj0_idx, lm_idx=lm0_idx)
        pos1 = self.landmark(obj_idx=obj1_idx, lm_idx=lm1_idx)
        return cckkVector2D(
            pos0=(pos0.x, pos0.y) if pos0 is not None else (0.0, 0.0),
            pos1=(pos1.x, pos1.y) if pos1 is not None else (0.0, 0.0),
        )

    def vectors(self, obj_idx: int = 0) -> dict[str, cckkVector2D]:
        return {}

    def angles(self, obj_idx: int = 0, round_to: int = 0) -> dict[str, float]:
        return {}

    def polyline(
        self, obj_idx: int = 0, poly_idx: int = 0, scale_to: list[int] = []
    ) -> np.ndarray:
        empty_pts = np.empty((0, 1, 2), dtype=np.int32)
        return empty_pts

    def wireframe(
        self, obj_idx: int = 0, scale_to: list[int] | None = []
    ) -> list[np.ndarray]:
        return []

    def hx_landmark(
        self, obj_idx: int = 0, lm_idx: int = 0, scale_to: list[int] = []
    ) -> list[cckkPosition]:
        hx_pos: list[cckkPosition] = []
        if self.num_hx_results() > 0:
            for hx_result in self._hx_results:
                if obj_idx >= 0 and obj_idx < len(hx_result) and len(hx_result) > 0:
                    obj = hx_result[obj_idx]
                    if (
                        lm_idx >= 0
                        and lm_idx < len(obj._positions)
                        and len(obj._positions) > 0
                    ):
                        # Create a new object so that the result is not modified
                        hx_pos.append(
                            obj._positions[lm_idx].scale_to(
                                scale_to=(
                                    scale_to if len(scale_to) >= 2 else self.scale_to
                                )
                            )
                        )

        return hx_pos

    def hx_pos_xyz(
        self, obj_idx: int = 0, lm_idx: int = 0, scale_to: list[int] = []
    ) -> list[list[int]]:
        hx_pos_xyz: list[list[int]] = []
        for pos in self.hx_landmark(obj_idx=obj_idx, lm_idx=lm_idx, scale_to=scale_to):
            hx_pos_xyz.append([int(pos.x), int(pos.y), int(pos.z)])
        return hx_pos_xyz

    def hx_pos_xy(
        self, obj_idx: int = 0, lm_idx: int = 0, scale_to: list[int] = []
    ) -> list[list[int]]:
        hx_pos_xy: list[list[int]] = []
        for pos in self.hx_landmark(obj_idx=obj_idx, lm_idx=lm_idx, scale_to=scale_to):
            hx_pos_xy.append([int(pos.x), int(pos.y)])
        return hx_pos_xy

    def hx_polyline(
        self, obj_idx: int = 0, poly_idx: int = 0, scale_to: list[int] = []
    ) -> np.ndarray:
        hx_pos_xy = self.hx_pos_xy(obj_idx=obj_idx, lm_idx=poly_idx, scale_to=scale_to)
        if len(hx_pos_xy) > 0:
            pline = np.array(hx_pos_xy, np.int32)
            pline = pline.reshape((-1, 1, 2))
        else:
            pline = np.empty((0, 1, 2), dtype=np.int32)

        return pline


class cckkMediaPipeResult(cckkEdgeAIResult):
    def __init__(self, name: str = "Result of MediaPipe AI task"):
        super().__init__(name=name)
        self.clear()

    def clear(self) -> None:
        super().clear()
        self._sides = []

    def side(self, obj_idx: int = 0) -> str:
        if obj_idx >= 0 and obj_idx < len(self._sides) and len(self._sides) > 0:
            return self._sides[obj_idx]
        else:
            return ""

    def side_obj_idx(self, side: str) -> int:
        ret_idx = -1  # Not found
        for i in range(len(self._sides)):
            if self.side(i) == side:
                ret_idx = i
        return ret_idx

    def pos_xyz_side(
        self, side: str, lm_idx: int = 0, scale_to: list[int] = []
    ) -> list[int]:
        obj_idx = self.side_obj_idx(side)
        pos = self.pos_xyz(obj_idx=obj_idx, lm_idx=lm_idx, scale_to=scale_to)
        if pos is None:
            return [0, 0, 0]
        return list(pos)

    def pos_xy_side(
        self, side: str, lm_idx: int = 0, scale_to: list[int] = []
    ) -> list[int]:
        pos = self.pos_xyz_side(side=side, lm_idx=lm_idx, scale_to=scale_to)
        return [pos[0], pos[1]]


class cckkEdgeAITask:
    def __init__(self, name: str = "Edge AI task"):
        print(f"Initializing Edge AI task {name}")
        self._name = name
        self.create_result()

    @property
    def name(self) -> str:
        return self._name

    @property
    def result(self) -> cckkEdgeAIResult:
        return self._result

    def run(self, data: Any = None) -> bool:
        """Run the Edge AI task and return success flag"""
        self._result.clear()
        return True

    def post_process(self) -> None:
        # Additional processing on result after running task
        pass

    def create_result(self) -> None:
        self._result = cckkEdgeAIResult(self.name + " result")

    def set_result_history(self, length: int = 10) -> None:
        self._result.history = length

    def close(self) -> None:
        pass


class cckkMediaPipeTask(cckkEdgeAITask):
    def __init__(
        self,
        task_path: str | None = None,
        task_file: str = "",
        name: str = "MediaPipe task",
    ):
        if task_path is None:
            _path = MODULE_DIR / "MediaPipe"
        else:
            _path = Path(task_path)

        super().__init__(name=name)
        self._task_path = str(_path)
        self._task_file = task_file
        self._task_path_file = str(_path / task_file)
        if self._task_path_file != "":
            self._base_options = mpt_python.BaseOptions(
                model_asset_path=self._task_path_file
            )
        else:
            self._base_options = mpt_python.BaseOptions()
        self._image = None
        self._skill = None

    @property
    def base_options(self):
        return self._base_options

    @property
    def image(self):
        return self._image

    @property
    def skill(self):
        return self._skill

    @property
    def result(self) -> cckkMediaPipeResult:
        return self._result

    def set_image(self, image: Any, image_format: Any = mp.ImageFormat.SRGB):
        self._image = mp.Image(image_format=image_format, data=image)

    def create_result(self) -> None:
        self._result = cckkMediaPipeResult(self.name + " result")

    def close(self) -> None:
        if self.skill is not None:
            self.skill.close()
        super().close()


cckkVectorMap = {
    "thumb-index": (4, 8),
    "thumb-middle": (4, 12),
    "thumb-ring": (4, 16),
    "thumb-pinky": (4, 8),
}

cckkAngleMap = {
    "thumb": (1, 2, 4),
    "index": (5, 6, 8),
    "middle": (9, 10, 12),
    "ring": (13, 14, 16),
    "pinky": (17, 18, 20),
}

cckkPolylineMap = {
    "hand": {
        0: [0, 5, 9, 13, 17, 0],  # Palm
        1: [0, 1, 2, 3, 4],  # Thumb
        2: [5, 6, 7, 8],  # Index
        3: [9, 10, 11, 12],  # Middle
        4: [13, 14, 15, 16],  # Ring
        5: [17, 18, 19, 20],  # Pinky
    }
}


class cckkMPHandResult(cckkMediaPipeResult):
    def populate(self, raw_result, clear_first: bool = True) -> None:
        # raw_result is a list of lists (List[List[NormalizedLandmark]]).
        # Each inner list corresponds to a single detected hand and contains 21 3D landmark points

        if clear_first:
            self.clear()
        self._raw_result = raw_result

        if not hasattr(raw_result, "hand_landmarks") or not hasattr(
            raw_result, "handedness"
        ):
            return

        if self._raw_result.hand_landmarks:
            num_objects = len(self._raw_result.hand_landmarks)
        else:
            num_objects = 0

        if (
            len(self._raw_result.handedness) < num_objects
            or len(self._raw_result.hand_landmarks) > num_objects
        ):
            return

        for obj_idx in range(num_objects):
            handedness = "Unknown"
            handedness = self._raw_result.handedness[obj_idx][0].category_name
            obj_name = f"{handedness} hand"

            obj_result = cckkObject(name=obj_name)
            obj_result._attributes["handedness"] = handedness
            obj_result._attributes["side"] = handedness
            self._sides.append(handedness)

            obj_lms = self._raw_result.hand_landmarks[obj_idx]
            for lm_idx, lm in enumerate(obj_lms):
                obj_result._positions.append(cckkPosition(x=lm.x, y=lm.y, z=lm.z))

            self._objects.append(obj_result)

            if hasattr(raw_result, "gestures"):
                obj_gestures = self._raw_result.gestures[obj_idx]
                self._objects[obj_idx]._attributes["label"] = obj_gestures[
                    0
                ].category_name

        self._hx_results.append(self._objects)

    def num_polylines(self, obj_idx: int = 0) -> int:
        if obj_idx >= 0 and obj_idx < self.num_objects():
            return 6
        else:
            return 0

    def descriptions(self, obj_idx: int = 0) -> dict[str, str]:
        desc: dict[str, str] = {}
        if 0 <= obj_idx < self.num_objects():
            lbl = self._objects[obj_idx].get("label")
            if lbl != "":
                desc["label"] = lbl

        angles = self.angles(obj_idx=obj_idx, round_to=45)
        count = 0
        for angle in angles.values():
            if angle == 0:
                count += 1
        desc["fingers"] = str(count)
        return desc

    def polyline(
        self, obj_idx: int = 0, poly_idx: int = 0, scale_to: list[int] | None = []
    ) -> np.ndarray:
        poly_map = cckkPolylineMap.get("hand", {})
        poly_points = poly_map.get(poly_idx, [])
        if len(poly_points) > 0:
            if scale_to is not None:
                pline = np.array(
                    [
                        self.pos_xy(obj_idx=obj_idx, lm_idx=lm_idx, scale_to=scale_to)
                        for lm_idx in poly_points
                    ],
                    np.int32,
                )
            else:
                pline = np.array(
                    [
                        self.pos_xy_raw(obj_idx=obj_idx, lm_idx=lm_idx)
                        for lm_idx in poly_points
                    ],
                    np.float32,
                )
        else:
            if scale_to is not None:
                pline = np.empty((0, 1, 2), dtype=np.int32)
            else:
                pline = np.empty((0, 1, 2), dtype=np.float32)

        pline = pline.reshape((-1, 1, 2))
        return pline

    def wireframe(
        self, obj_idx: int = 0, scale_to: list[int] | None = []
    ) -> list[np.ndarray]:
        wf: list[np.ndarray] = []
        for poly_idx in range(self.num_polylines(obj_idx=obj_idx)):
            pline = self.polyline(obj_idx=obj_idx, poly_idx=poly_idx, scale_to=scale_to)
            if pline is not None and len(pline) > 0:
                wf.append(pline)
        return wf

    def vector_lms(
        self, obj_idx: int = 0, lm0_idx: int = 0, lm1_idx: int = 0
    ) -> cckkVector2D:
        pos0 = self.landmark(obj_idx=obj_idx, lm_idx=lm0_idx)
        pos1 = self.landmark(obj_idx=obj_idx, lm_idx=lm1_idx)
        if pos0 is not None and pos1 is not None:
            return cckkVector2D(pos0=(pos0.x, pos0.y), pos1=(pos1.x, pos1.y))
        else:
            return cckkVector2D(pos0=(0.0, 0.0), pos1=(0.0, 0.0))

    def vectors(self, obj_idx: int = 0) -> dict[str, cckkVector2D]:
        vectors: dict[str, cckkVector2D] = {}
        for name, (lm0_idx, lm1_idx) in cckkVectorMap.items():
            vector = self.vector_lms(obj_idx=obj_idx, lm0_idx=lm0_idx, lm1_idx=lm1_idx)
            vectors[name] = vector
        return vectors

    def angles(self, obj_idx: int = 0, round_to: int = 0) -> dict[str, float]:
        angles: dict[str, float] = {}
        for joint_name, (lm0_idx, lm1_idx, lm2_idx) in cckkAngleMap.items():
            joint_angle = cckkAngle2D(
                pos0=self.pos_xy_raw(obj_idx=obj_idx, lm_idx=lm0_idx),
                pos1=self.pos_xy_raw(obj_idx=obj_idx, lm_idx=lm1_idx),
                pos2=self.pos_xy_raw(obj_idx=obj_idx, lm_idx=lm2_idx),
            )
            if round_to > 0:
                angles[joint_name] = joint_angle.angle_round(round_to=round_to)
            else:
                angles[joint_name] = joint_angle.angle
        return angles

    def post_process(self):
        # Add Position 21 (centre of palm) for each hand
        palm_points = [0, 5, 17]
        for obj_idx in range(self.num_objects()):
            total_x = total_y = total_z = 0
            for p in palm_points:
                if (pos := self.landmark(obj_idx=obj_idx, lm_idx=p)) is not None:
                    total_x += pos.x
                    total_y += pos.y
                    total_z += pos.z

            self._objects[obj_idx]._positions.append(
                cckkPosition(
                    x=total_x / len(palm_points),
                    y=total_y / len(palm_points),
                    z=total_z / len(palm_points),
                )
            )


class cckkMPHandRecogniser(cckkMediaPipeTask):
    def __init__(
        self,
        num_hands: int = 1,
        recognise_gestures: bool = False,
        task_path: str | None = None,
        name: str = "Hand Recogniser task",
    ):
        self._recognise_gestures = recognise_gestures
        task_file = (
            "gesture_recognizer.task"
            if self._recognise_gestures
            else "hand_landmarker.task"
        )
        super().__init__(task_path=task_path, task_file=task_file, name=name)

        if self._recognise_gestures:
            options = vision.GestureRecognizerOptions(
                base_options=self.base_options, num_hands=num_hands
            )
            self._skill = vision.GestureRecognizer.create_from_options(options)
        else:
            options = vision.HandLandmarkerOptions(
                base_options=self.base_options, num_hands=num_hands
            )
            self._skill = vision.HandLandmarker.create_from_options(options)

    def create_result(self) -> None:
        self._result = cckkMPHandResult(self.name + " result")

    def run(self, data: Any = None) -> bool:
        if data is not None:
            self.set_image(data)

        if self.skill is not None:
            if self._recognise_gestures:
                raw_result = self.skill.recognize(self.image)
            else:
                raw_result = self.skill.detect(self.image)
            self._result.populate(raw_result, clear_first=True)
        return self._result.success

    def post_process(self) -> None:
        if type(self.result) is cckkMPHandResult:
            self.result.post_process()
