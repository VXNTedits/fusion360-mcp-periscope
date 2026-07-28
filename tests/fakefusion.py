"""A deliberately small stand-in for the parts of the Fusion API PERISCOPE reads.

This is NOT an attempt to mock the Fusion API -- the spec rightly calls that
over-engineering. It is the smallest set of duck-typed objects that lets two
things be exercised without Fusion running:

  1. The extractor's *shaping* logic: does a design with two rigid groups, a
     joint and a conflicting assembly constraint produce the payload we claim?
  2. The bridge's *plumbing*: HTTP, auth, CustomEvent marshaling, timeouts,
     error envelopes -- all of which are pure infrastructure and have nothing
     to learn from a real Fusion session.

What it cannot tell us is whether the real API behaves as the stubs say. That
is what `probe_api` against a live session is for.

The scenario built by `build_scenario()` is the spec's canonical acceptance
case: two components in two rigid groups, one joint, and one assembly
constraint deliberately left in an error state.
"""

import threading
import time

# -- object-model plumbing --------------------------------------------------


class Base:
    """Mimics adsk.core.Base: everything has objectType and isValid."""

    _TYPE = "adsk::core::Base"

    @property
    def objectType(self):
        return self._TYPE

    @property
    def isValid(self):
        return True


class Collection(Base):
    """Fusion collections expose count + item(i), which is what safe.iterate uses."""

    _TYPE = "adsk::core::Collection"

    def __init__(self, items=None):
        self._items = list(items or [])

    @property
    def count(self):
        return len(self._items)

    def item(self, index):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def itemByName(self, name):
        for item in self._items:
            if getattr(item, "name", None) == name:
                return item
        return None

    def __len__(self):
        return len(self._items)

    def __iter__(self):
        return iter(self._items)

    def append(self, item):
        self._items.append(item)


class Hostile(Base):
    """An entity that raises on every read.

    The spec is explicit that one entity failing to serialise must not cost the
    whole payload, so the fixture ships something that always fails.
    """

    _TYPE = "adsk::fusion::HostileEntity"

    def __getattr__(self, name):
        raise RuntimeError("simulated Fusion API failure reading %r" % name)


# -- units -------------------------------------------------------------------


class UnitsManager(Base):
    _TYPE = "adsk::core::UnitsManager"

    def __init__(self, default_length="mm"):
        self.internalUnits = "cm"
        self.defaultLengthUnits = default_length

    def formatValue(self, value, units="DefaultDistance", precision=-1, *args, **kwargs):
        if units in ("deg", "rad"):
            return "%.2f deg" % (value * 57.29577951308232 if units == "rad" else value)
        return "%.2f mm" % (value * 10.0)


class Parameter(Base):
    _TYPE = "adsk::fusion::ModelParameter"

    def __init__(self, name, value, expression=None, unit="mm", comment="", role=None):
        self.name = name
        self.value = value
        self.expression = expression if expression is not None else str(value)
        self.unit = unit
        self.comment = comment
        self.isFavorite = False
        self.isDeletable = True
        self.entityToken = "tok:param:" + name
        self.role = role
        self.createdBy = None


# -- assembly ----------------------------------------------------------------


class Component(Base):
    _TYPE = "adsk::fusion::Component"

    def __init__(self, name):
        self.name = name
        self.id = "cid:" + name
        self.partNumber = name.upper()
        self.description = ""
        self.entityToken = "tok:comp:" + name
        self.revisionId = "rev1"
        self.occurrences = Collection()
        self.joints = Collection()
        self.asBuiltJoints = Collection()
        self.rigidGroups = Collection()
        self.assemblyConstraints = Collection()
        self.jointOrigins = Collection()
        self.modelParameters = Collection()
        self.bRepBodies = Collection()
        self.allOccurrences = Collection()
        self.allJoints = []
        self.allAsBuiltJoints = []
        self.allJointOrigins = []
        self.allRigidGroups = []
        self.allAssemblyConstraints = []


class Occurrence(Base):
    _TYPE = "adsk::fusion::Occurrence"

    def __init__(self, name, component, path=None, grounded=False):
        self.name = name
        self.component = component
        self.fullPathName = path or name
        self.entityToken = "tok:occ:" + self.fullPathName
        self.isGrounded = grounded
        self.isGroundToParent = False
        self.isLightBulbOn = True
        self.isVisible = True
        self.isReferencedComponent = False
        self.isActive = False
        self.isIsolated = False
        self.childOccurrences = Collection()
        self.joints = Collection()
        self.rigidGroups = Collection()
        self.asBuiltJoints = Collection()
        self.bRepBodies = Collection()
        self.assemblyContext = None
        self.timelineObject = None


class Face(Base):
    """Stands in for a BRepFace, including the surface geometry we classify on."""

    _TYPE = "adsk::fusion::BRepFace"

    def __init__(self, name, surface, occurrence=None):
        self.name = name
        self.entityToken = "tok:face:" + name
        self.geometry = _Surface(surface)
        self.assemblyContext = occurrence
        self.body = None


class _Surface(Base):
    def __init__(self, kind):
        self._TYPE = "adsk::core::" + kind


class TimelineObject(Base):
    _TYPE = "adsk::fusion::TimelineObject"

    def __init__(self, index, name, entity=None, health=0, message="",
                 suppressed=False, rolled_back=False):
        self.index = index
        self.name = name
        self.entity = entity
        self.healthState = health
        self.errorOrWarningMessage = message
        self.isSuppressed = suppressed
        self.isRolledBack = rolled_back
        self.isGroup = False
        self.parentGroup = None
        self.entityToken = "tok:tl:%d" % index


class JointMotion(Base):
    _TYPE = "adsk::fusion::RevoluteJointMotion"

    def __init__(self, joint_type=1):
        self.jointType = joint_type


class JointGeometry(Base):
    _TYPE = "adsk::fusion::JointGeometry"

    def __init__(self, entity_one, geometry_type=6, key_point=3):
        self.geometryType = geometry_type
        self.keyPointType = key_point
        self.entityOne = entity_one
        self.entityTwo = None
        self.origin = _Point(0.0, 0.0, 0.0)


class _Point(Base):
    def __init__(self, x, y, z):
        self.x, self.y, self.z = x, y, z


class Joint(Base):
    _TYPE = "adsk::fusion::Joint"

    def __init__(self, name, occ_one, occ_two, health=0, message="", motion_type=1):
        self.name = name
        self.entityToken = "tok:joint:" + name
        self.occurrenceOne = occ_one
        self.occurrenceTwo = occ_two
        self.healthState = health
        self.errorOrWarningMessage = message
        self.isSuppressed = False
        self.isLocked = False
        self.isFlipped = False
        self.isLightBulbOn = True
        self.isVisible = True
        self.parentComponent = None
        self.jointMotion = JointMotion(motion_type)
        self.offset = Parameter("j_offset", 0.5)
        self.offsetX = None
        self.offsetY = None
        self.angle = Parameter("j_angle", 0.0, unit="deg")
        self.geometryOrOriginOne = None
        self.geometryOrOriginTwo = None
        self.geometricRelationships = Collection()
        self.timelineObject = None
        self.assemblyContext = None


class RigidGroup(Base):
    _TYPE = "adsk::fusion::RigidGroup"

    def __init__(self, name, occurrences):
        self.name = name
        self.entityToken = "tok:rg:" + name
        self.occurrences = Collection(occurrences)
        self.isSuppressed = False
        self.isVisible = True
        self.parentComponent = None
        self.assemblyContext = None
        self.timelineObject = None
        # Deliberately no healthState: matches the real API, and exercises the
        # extractor's timeline fallback.


class GeometricRelationship(Base):
    _TYPE = "adsk::fusion::GeometricRelationship"

    def __init__(self, name, entity_one, entity_two, is_mate=True, offset=None, flipped=False):
        self.name = name
        self.entityOne = entity_one
        self.entityTwo = entity_two
        self.isMate = is_mate
        self.isFlipped = flipped
        self.isSuppressed = False
        self.isTemporary = False
        self.offsetOrAngle = offset
        self.offsetOrAngleValue = None
        self.angleReferenceEntity = None
        self.parent = None


class AssemblyConstraint(Base):
    _TYPE = "adsk::fusion::AssemblyConstraint"

    def __init__(self, name, relationships, health=0, message=""):
        self.name = name
        self.entityToken = "tok:ac:" + name
        self.healthState = health
        self.errorOrWarningMessage = message
        self.isSuppressed = False
        self.isLightBulbOn = True
        self.isVisible = True
        self.parentComponent = None
        self.assemblyContext = None
        self.geometricRelationships = Collection(relationships)
        self.timelineObject = None


class Timeline(Collection):
    _TYPE = "adsk::fusion::Timeline"

    def __init__(self, items=None, marker=None):
        super().__init__(items)
        self.markerPosition = len(self._items) if marker is None else marker
        self.timelineGroups = Collection()


class Design(Base):
    _TYPE = "adsk::fusion::Design"

    def __init__(self, root, timeline, user_params, all_params, design_type=1):
        self.rootComponent = root
        self.timeline = timeline
        self.userParameters = Collection(user_params)
        self.allParameters = Collection(all_params)
        self.designType = design_type
        self.unitsManager = UnitsManager()
        self.fusionUnitsManager = _FusionUnits()
        self.activeComponent = root
        self.isRootComponentActive = True
        self.isConfiguredDesign = False

    def findEntityByToken(self, token):
        return []


class _FusionUnits(Base):
    def __init__(self):
        self.unitSystem = 1


# -- application layer -------------------------------------------------------


class Document(Base):
    _TYPE = "adsk::core::Document"

    def __init__(self, name, design=None, active=True):
        self.name = name
        self._design = design
        self.isActive = active
        self.isModified = True
        self.isSaved = False
        self.version = "1"
        self.products = _Products(design)


class _Products(Collection):
    def __init__(self, design):
        super().__init__([design] if design is not None else [])

    def itemByProductType(self, product_type):
        return self._items[0] if self._items else None


class Selection(Base):
    _TYPE = "adsk::core::Selection"

    def __init__(self, entity, point=None):
        self.entity = entity
        self.point = point or _Point(1.0, 2.0, 3.0)


class UserInterface(Base):
    _TYPE = "adsk::core::UserInterface"

    def __init__(self, selections=None, workspace="Design", command=""):
        self.activeSelections = Collection(selections or [])
        self.activeWorkspace = _Workspace(workspace)
        self.activeCommand = command

    def messageBox(self, *args, **kwargs):
        raise AssertionError("PERISCOPE must never show a message box from the bridge")


class _Workspace(Base):
    def __init__(self, name):
        self.name = name
        self.id = "FusionSolidEnvironment"
        self.productType = "DesignProductType"


class Viewport(Base):
    _TYPE = "adsk::core::Viewport"

    def __init__(self, width=1920, height=1080, fail=False):
        self.width = width
        self.height = height
        self.camera = _Camera()
        self.visualStyle = 4
        self._fail = fail
        self.saved_calls = []

    def saveAsImageFile(self, filename, width, height):
        self.saved_calls.append((filename, width, height))
        if self._fail:
            return False
        # A one-pixel PNG is enough to prove the round trip.
        with open(filename, "wb") as fh:
            fh.write(_ONE_PIXEL_PNG)
        return True


class _Camera(Base):
    def __init__(self):
        self.cameraType = 0
        self.eye = _Point(10.0, 10.0, 10.0)
        self.target = _Point(0.0, 0.0, 0.0)
        self.upVector = _Point(0.0, 0.0, 1.0)
        self.perspectiveAngle = 0.5


_ONE_PIXEL_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06"
    b"\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05"
    b"\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class CustomEvent:
    """Mimics adsk.core.CustomEvent: handlers are added and fired by name."""

    def __init__(self, event_id):
        self.eventId = event_id
        self.handlers = []

    def add(self, handler):
        self.handlers.append(handler)
        return True

    def remove(self, handler):
        if handler in self.handlers:
            self.handlers.remove(handler)
        return True


class CustomEventArgs:
    def __init__(self, additional_info):
        self.additionalInfo = additional_info


class CustomEventHandler:
    """Base class the bridge subclasses; the real one comes from adsk.core."""

    def notify(self, args):  # pragma: no cover - overridden
        raise NotImplementedError


class Application(Base):
    """Fake Fusion Application with a simulated main thread.

    The main-thread simulation is the point: `fireCustomEvent` queues work that
    a single dedicated thread runs, exactly as Fusion does. `block(seconds)`
    stalls that thread the way a modal dialog does, which is how the
    `fusion_busy` path gets tested without opening a dialog in Fusion.
    """

    _TYPE = "adsk::core::Application"

    def __init__(self, documents=None, ui=None, viewport=None, version="2704.1.36"):
        self.version = version
        self.userName = "test.user"
        self.isOffLine = False
        self.hasActiveJobs = False
        self.isStartupComplete = True
        self.documents = Collection(documents or [])
        self.userInterface = ui or UserInterface()
        self.activeViewport = viewport or Viewport()
        self._events = {}
        self._queue = []
        self._queue_lock = threading.Lock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._blocked_until = 0.0
        self._thread = threading.Thread(target=self._pump, name="fake-fusion-main", daemon=True)
        self._thread.start()

    # -- main-thread simulation ------------------------------------------

    def _pump(self):
        while not self._stop.is_set():
            self._wake.wait(timeout=0.05)
            self._wake.clear()
            while True:
                now = time.time()
                if now < self._blocked_until:
                    time.sleep(min(0.05, self._blocked_until - now))
                    break
                with self._queue_lock:
                    if not self._queue:
                        break
                    event_id, info = self._queue.pop(0)
                event = self._events.get(event_id)
                if event is None:
                    continue
                for handler in list(event.handlers):
                    try:
                        handler.notify(CustomEventArgs(info))
                    except Exception:  # noqa: BLE001
                        pass

    def block(self, seconds):
        """Simulate a modal dialog holding Fusion's main thread."""
        self._blocked_until = time.time() + seconds

    def shutdown(self):
        self._stop.set()
        self._wake.set()
        self._thread.join(timeout=2.0)

    # -- the CustomEvent API ---------------------------------------------

    def registerCustomEvent(self, event_id):
        event = CustomEvent(event_id)
        self._events[event_id] = event
        return event

    def unregisterCustomEvent(self, event_id):
        return self._events.pop(event_id, None) is not None

    def fireCustomEvent(self, event_id, additional_info=""):
        if event_id not in self._events:
            return False
        with self._queue_lock:
            self._queue.append((event_id, additional_info))
        self._wake.set()
        return True

    # -- product access ---------------------------------------------------

    @property
    def activeDocument(self):
        for document in self.documents:
            if document.isActive:
                return document
        return None

    @property
    def activeProduct(self):
        document = self.activeDocument
        return document._design if document is not None else None


# -- the canonical scenario --------------------------------------------------


def build_scenario(with_hostile_entity=True):
    """The spec's acceptance fixture, as a fake design.

    Two components in two rigid groups, one healthy joint, one assembly
    constraint left in an error state with Fusion's real conflict wording, one
    grounded occurrence inside a rigid group, one occurrence shared between two
    rigid groups, and (optionally) an entity that raises on every read.
    """
    root = Component("Assembly")
    bracket = Component("Bracket")
    plate = Component("Plate")
    bolt = Component("Bolt")

    occ_bracket = Occurrence("Bracket:1", bracket, "Bracket:1", grounded=True)
    occ_plate = Occurrence("Plate:1", plate, "Plate:1")
    occ_bolt = Occurrence("Bolt:1", bolt, "Bracket:1/Bolt:1")
    occ_bracket.childOccurrences.append(occ_bolt)
    occ_bolt.assemblyContext = occ_bracket

    root.occurrences = Collection([occ_bracket, occ_plate])
    root.allOccurrences = Collection([occ_bracket, occ_bolt, occ_plate])

    face_bracket = Face("BracketFace", "Plane", occ_bracket)
    face_plate = Face("PlateFace", "Plane", occ_plate)
    bore_bracket = Face("BracketBore", "Cylinder", occ_bracket)
    bore_bolt = Face("BoltShaft", "Cylinder", occ_bolt)

    joint = Joint("Rev1", occ_bracket, occ_plate)
    joint.parentComponent = root
    joint.geometryOrOriginOne = JointGeometry(face_bracket)
    joint.geometryOrOriginTwo = JointGeometry(face_plate)

    # The motivating bug, reproduced: an Align/mate with a distance offset that
    # Fusion has flagged as conflicting.
    offset_param = Parameter("d12", 1.25, expression="12.5 mm")
    align = GeometricRelationship("Align1", face_bracket, face_plate, is_mate=True,
                                  offset=offset_param)
    concentric = GeometricRelationship("Center1", bore_bracket, bore_bolt, is_mate=True)
    bad_constraint = AssemblyConstraint(
        "Align1", [align], health=2,
        message=("The selected geometry conflicts with previous selections in the table "
                 "or previous constraints in the timeline."),
    )
    good_constraint = AssemblyConstraint("Center1", [concentric], health=0)
    bad_constraint.parentComponent = root
    good_constraint.parentComponent = root

    # occ_plate is in BOTH groups: the shared-member case get_rigid_groups
    # exists to surface.
    group_a = RigidGroup("RigidGroup1", [occ_bracket, occ_plate])
    group_b = RigidGroup("RigidGroup2", [occ_plate, occ_bolt])

    timeline_items = [
        TimelineObject(0, "Bracket:1", occ_bracket),
        TimelineObject(1, "Plate:1", occ_plate),
        TimelineObject(2, "RigidGroup1", group_a),
        TimelineObject(3, "RigidGroup2", group_b, health=1,
                       message="Rigid group members are already fixed by another relationship."),
        TimelineObject(4, "Rev1", joint),
        TimelineObject(5, "Align1", bad_constraint, health=2,
                       message=("The selected geometry conflicts with previous selections in "
                                "the table or previous constraints in the timeline.")),
        TimelineObject(6, "Center1", good_constraint),
        TimelineObject(7, "Fillet1", None, suppressed=True),
    ]
    timeline = Timeline(timeline_items, marker=8)

    joint.timelineObject = timeline_items[4]
    group_a.timelineObject = timeline_items[2]
    group_b.timelineObject = timeline_items[3]
    bad_constraint.timelineObject = timeline_items[5]
    good_constraint.timelineObject = timeline_items[6]

    root.allJoints = [joint]
    root.allRigidGroups = [group_a, group_b]
    root.allAssemblyConstraints = [bad_constraint, good_constraint]
    root.allAsBuiltJoints = []
    root.allJointOrigins = []
    if with_hostile_entity:
        root.allJoints.append(Hostile())

    user_params = [
        Parameter("plate_thickness", 0.6, expression="6 mm", comment="stock"),
        Parameter("bolt_dia", 0.5, expression="5 mm"),
    ]
    model_params = user_params + [Parameter("d12", 1.25, expression="12.5 mm", role="offset")]

    design = Design(root, timeline, user_params, model_params)
    document = Document("PeriscopeTest v3", design, active=True)
    other = Document("SomeDrawing", None, active=False)

    ui = UserInterface(selections=[Selection(face_plate)], command="")
    app = Application(documents=[document, other], ui=ui)
    return app, design
