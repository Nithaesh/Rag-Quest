export function AskSkeleton() {
  return (
    <main className="px-6 md:px-14 pt-8 md:pt-12 pb-32 mx-auto w-full max-w-[1220px]" aria-busy="true">
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-8">
        <div className="lg:col-span-7 space-y-4">
          <div className="skeleton-block h-12 w-3/4" />
          <div className="skeleton-block h-5 w-1/2" />
          <div className="skeleton-block h-28 w-full mt-4" />
        </div>
        <div className="lg:col-span-5">
          <div className="skeleton-block h-72 w-full" />
        </div>
      </div>
    </main>
  );
}

export function InvestigationSkeleton() {
  return (
    <main className="px-6 md:px-10 py-8 flex flex-col md:flex-row gap-8 md:gap-12" aria-busy="true">
      <div className="hidden md:flex flex-col items-center gap-6 w-[56px]">
        <div className="skeleton-block w-4 h-4 rounded-full" />
        <div className="skeleton-block w-4 h-4 rounded-full" />
        <div className="skeleton-block w-4 h-4 rounded-full" />
      </div>
      <div className="flex-1 max-w-[72ch] space-y-5">
        <div className="skeleton-block h-10 w-4/5" />
        <div className="skeleton-block h-36 w-full" />
        <div className="skeleton-block h-4 w-full" />
        <div className="skeleton-block h-4 w-5/6" />
      </div>
    </main>
  );
}

export function ReportSkeleton() {
  return (
    <main className="px-6 py-12 pb-32 mx-auto w-full max-w-[680px] space-y-6" aria-busy="true">
      <div className="skeleton-block h-10 w-2/3" />
      <div className="skeleton-block h-28 w-full" />
      <div className="skeleton-block h-44 w-full" />
    </main>
  );
}

export function SourcesSkeleton() {
  return (
    <main className="px-6 md:px-14 py-12 pb-32 max-w-[820px] space-y-6" aria-busy="true">
      <div className="skeleton-block h-10 w-40" />
      <div className="skeleton-block h-36 w-full" />
      <div className="skeleton-block h-48 w-full" />
    </main>
  );
}
