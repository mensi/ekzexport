from typing import TypedDict


class Address(TypedDict):
    addressNumber: str
    street: str
    houseNumber: str
    houseNumberDetails: str
    locationDetails: str
    floor: str
    postalCode: str
    city: str


class ISDContract(TypedDict):
    """Used for the contracts property in InstallationSelectionData."""

    gpart: str
    vkonto: str
    vertrag: str
    anlage: str
    vstelle: str
    haus: str
    einzdat: str
    auszdat: str | None
    sparte: str


class ISDAnlage(TypedDict):
    """Used for the eanl property in InstallationSelectionData."""

    anlage: str
    sparte: str
    vstelle: str
    anlart: str
    spebene: str
    zzenergietraeger: str | None
    zzevgstat: str | None
    zzevganlage: str | None
    eanlhTariftyp: str
    eanlhAbleinh: str


class ISDStelle(TypedDict):
    vstelle: str
    haus: str
    eigent: str
    vbsart: str
    lgzusatz: str
    floor: str
    zzlage: str
    zzlgzusatz: str
    iflotZzanobjart: str
    iflotZzeigen: str
    iflotZzegid: str
    address: Address


class ISDFkkVkp(TypedDict):
    vkont: str
    gpart: str
    opbuk: str
    stdbk: str
    abrwe: str | None
    abwra: str | None
    abwma: str | None
    ebvty: str | None
    abvty: str
    ezawe: str
    azawe: str
    vkpbz: str
    ktokl: str
    consolidatorId: str
    zzRechDet: str


class InstallationSelectionData(TypedDict):
    """Return schema for /consumption-view/v1/installation-selection-data?installationVariant=CONSUMPTION"""

    contracts: list[ISDContract]
    eanl: list[ISDAnlage]
    evbs: list[ISDStelle]
    fkkvkp: list[ISDFkkVkp]
    commonData: str | None


class IDProperty(TypedDict):
    property: str
    ab: str
    bis: str


class InstallationData(TypedDict):
    """Return schema for /consumption-view/v1/installation-data?installationId=..."""

    status: list[IDProperty]


class Value(TypedDict):
    value: float
    timestamp: int
    date: str
    time: str
    status: str


class Series(TypedDict):
    level: str
    energyType: str | None
    sourceType: str | None
    tariffType: str
    ab: str
    bis: str
    values: list[Value]


class ConsumptionData(TypedDict):
    """Return schema for /consumption-view/v1/consumption-data?installationId=..."""

    series: Series | None
    seriesHt: Series | None
    seriesNetz: Series | None
    seriesNetzHt: Series | None
    seriesNetzNt: Series | None
    seriesNt: Series | None


class LegManager(TypedDict):
    managerId: str  # Ultra long hex string
    managerName: str
    secondManagerName: str
    secondManagerEmail: str
    SecondManagerPhone: str


class LegZone(TypedDict):
    zoneId: str | None
    name: str | None
    gemeindeName: str | None
    unterwerk: str | None
    uwName: str | None
    uwGemeinde: str | None


class LegStatus(TypedDict):
    statusId: str  # ANGELEGT, QUALIFIZIERT, ...
    statusDate: str  # YYYY-MM-DD


class LegHeader(TypedDict):
    legId: str  # The long LEG ID used in other API calls
    descriptiveId: str  # A shorter (numeric, leading zeros) ID
    description: str  # User-defined name
    manager: LegManager
    zone: LegZone  # Does not always appear to be populated
    gridLevel: str  # Numeric grid level
    expectedActivationDate: str | None  # YYYY-MM-DD
    expectedInactivationDate: str | None
    expectedDissolutionDate: str | None
    legStatus: list[LegStatus]


class LegHeaders(TypedDict):
    """Return schema for /leg-manager-dashboard/v1/leg-headers"""

    legHeaders: list[LegHeader]


class LegKpi(TypedDict):
    numberOfParticipants: int
    numberOfMeteringPoints: int
    sumModulePower: float
    sumConnectionPower: float
    minimumQuota: float
    reductionRateOfGridFees: float  # Percentage of net fee reduction, e.g. 40.0 for 40%
    qualified: bool


class LegMeteringPointSpecs(TypedDict):
    zoneId: str
    modulePower: float
    connectionPower: float
    trafostation: str
    gridLevel: str
    producer: bool
    smartMeter: bool
    validRateCategory: bool
    legId: str


class LegMeteringPointOrt(TypedDict):
    vstelle: str
    anlage: str
    anlageart: str
    locationStreet: str
    locationHousenumber: str | None
    locationHousenumber2: str | None
    locationPostal: str | None
    locationCity: str | None
    locationCountry: str | None  # CH


class LegMeteringPoint(TypedDict):
    meteringPointId: str  # CH12345....
    businessPartnerId: str  # Ultra long hex string
    specifications: LegMeteringPointSpecs
    ort: LegMeteringPointOrt


class LegMeteringPointStatus(TypedDict):
    meteringPointId: str
    businessPartnerId: str
    legId: str
    participantStatus: str
    participantStatusDate: str
    progAktivierungsDatum: str
    progDeaktivierungsDatum: str | None


class LegInvitation(TypedDict):
    invitationCode: str
    legId: str
    email: str
    createdAt: str
    expiredAt: str | None
    revokedAt: str | None
    redeemedAt: str | None
    declinedAt: str | None
    gpart: str  # Ultra long hex ID


class NamePerson(TypedDict):
    titleKey: str
    titleText: str
    firstNamePerson1: str | None
    lastNamePerson1: str | None
    firstNamePerson2: str | None
    lastNamePerson2: str | None
    birthdate: str | None
    secondPerson: bool


class NameOrganization(TypedDict):
    name1: str | None
    name2: str | None
    name3: str | None
    name4: str | None


class Name(TypedDict):
    salutation: str
    type: str  # PERSON, ORGANISATION, ...
    namePerson: NamePerson
    nameOrga: NameOrganization
    nameGroup: dict


class CommunicationData(TypedDict):
    email: str | None
    phone: str | None
    fax: str | None
    mobile: str | None


class GpartData(TypedDict):
    gpart: str  # Ultra long hex ID
    name: Name
    type: str  # PERSON, ...
    communicationData: CommunicationData
    address: str | None  # ???


class LegTimelimits(TypedDict):
    legActivationDate: str  # YYYY-MM-DD
    legDeactivationDate: str  # YYYY-MM-DD
    legDissolutionDate: str  # YYYY-MM-DD
    meteringPointActivationDate: str  # YYYY-MM-DD


class LegDetails(TypedDict):
    legId: str  # The long LEG ID
    kpi: LegKpi  # Some key numbers for the LEG
    basisInfo: LegHeader
    meteringPointList: list[LegMeteringPoint]
    meteringPointStatusList: list[LegMeteringPointStatus]
    managerMeteringPointList: list[LegMeteringPoint]  # ???
    managerMeteringPointStatusList: list[LegMeteringPointStatus]  # ???
    invitations: list[LegInvitation]
    gpartCommonData: list[GpartData]
    timeLimits: LegTimelimits


class LegDetailsResponse(TypedDict):
    """Return schema for /leg-manager-dashboard/v1/leg-details"""

    legDetails: LegDetails
