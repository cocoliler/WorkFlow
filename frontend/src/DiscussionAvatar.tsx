const rolePaths: Record<string, string> = {
  host: 'M4 4h16v6H4zM12 10v5m-6 0h12M6 15v5m12-5v5',
  product: 'M8 5H5v16h14V5h-3M8 3h8v4H8zM9 11h6m-6 4h6',
  designer: 'm4 16-1 5 5-1L21 7l-4-4ZM14 6l4 4',
  architect: 'm12 2 9 5-9 5-9-5 9-5ZM3 12l9 5 9-5M3 17l9 5 9-5',
  challenger: 'M12 3 2 20h20L12 3Zm0 6v4m0 3h.01',
  reviewer: 'M14 3H5v18h14V8l-5-5Zm0 0v5h5m-10 7 2 2 4-5',
  user: 'M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0Z',
};

export function DiscussionAvatar({ role }: { role: string }) {
  const icon = Object.hasOwn(rolePaths, role) ? rolePaths[role] : 'M5 5h14v11H9l-4 4zM8 9h8m-8 3h5';
  return <span className="discussion-avatar" data-role={role} aria-hidden="true">
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.55" strokeLinecap="round" strokeLinejoin="round">
      <path d={icon} />
    </svg>
  </span>;
}
