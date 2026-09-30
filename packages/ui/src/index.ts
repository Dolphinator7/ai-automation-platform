export interface ButtonProps {
  label: string;
  variant?: 'primary' | 'secondary';
  disabled?: boolean;
}

export function Button({ label, variant = 'primary', disabled = false }: ButtonProps) {
  return {
    label,
    variant,
    disabled,
  };
}
