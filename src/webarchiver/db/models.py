from webarchiver.db.model_base import Base

from webarchiver.db.model_captures import Artifact, ArtifactFile, GetCapture, PostCapture, ReplayUrlkeyCaptureIndex
from webarchiver.db.model_codes import ContentTypeCode, CrawlerScript, RequestMethodCode, SchemeCode, ScriptTrial
from webarchiver.db.model_frontier import FrontierAttempt, FullDomain, TopicFrontierState, TopicPageLabelRecord, TopicScorerVersion, TopicTermCandidate, Url
from webarchiver.db.model_site_ai import (
    ApexCredential,
    ApexDomain,
    ApexSession,
    PendingHumanChallenge,
    ProxyEndpoint,
    SiteAiPackage,
    SiteAiRecordView,
    SiteAiTrialRun,
)
