import { redirect } from 'next/navigation';

export default function EditWorkflowPage({ params }: { params: { id: string } }) {
  redirect(`/workflows/${params.id}`);
}
