from crawler.adapters.academic.campusfrance_fr import CampusFrance
from crawler.adapters.academic.daad_de import DAAD
from crawler.adapters.academic.educanada_ca import EduCanada
from crawler.adapters.academic.studienwahl_at import Studienwahl
from crawler.adapters.academic.studyinfo_fi import Studyinfo
from crawler.adapters.academic.univ_admissions_se import UniversityAdmissions
from crawler.adapters.base import BasePortalAdapter
from crawler.adapters.work.eures_nl import EuresNetherlands
from crawler.adapters.work.govuk_jobs import GovUKJobs
from crawler.adapters.work.jobbank_ca import JobBank
from crawler.adapters.work.jobs_ie import JobsIreland
from crawler.adapters.work.make_it_in_de import MakeItInGermany
from crawler.adapters.work.work_in_at import WorkInAustria
from crawler.adapters.work.work_in_fi import WorkInFinland

REGISTRY: dict[str, type[BasePortalAdapter]] = {
    cls.name: cls for cls in (
        DAAD, Studienwahl, EduCanada, Studyinfo, UniversityAdmissions, CampusFrance,
        MakeItInGermany, JobBank, EuresNetherlands, WorkInAustria, JobsIreland, GovUKJobs, WorkInFinland,
    )
}
