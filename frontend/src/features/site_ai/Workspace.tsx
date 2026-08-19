import { useCallback, useState } from 'react';
import { ApexWorkflow } from './components/ApexWorkflow';
import { JobList } from './components/JobList';
import { JobReview } from './components/JobReview';
import { PackageRegistry } from './components/PackageRegistry';

export const SiteAiWorkspace = () => {
  const [selectedJobId, setSelectedJobId] = useState<number | null>(null);
  const selectJob = useCallback((jobId: number) => setSelectedJobId(jobId), []);

  return (
    <div className="page-stack" aria-label="Site AI">
      <div className="two-column">
        <ApexWorkflow onJobStarted={selectJob} />
        <JobList selectedJobId={selectedJobId} onSelect={selectJob} />
      </div>
      <JobReview jobId={selectedJobId} onJobSelected={selectJob} />
      <PackageRegistry onJobStarted={selectJob} />
    </div>
  );
};
