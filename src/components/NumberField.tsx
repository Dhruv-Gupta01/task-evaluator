import { useEffect, useState } from "react";
import { Input } from "@/components/ui/input";

/**
 * A number box you can clear and retype. A plain `value={n}` box that turns every keystroke into a
 * number cannot be emptied (the empty text becomes 0 and 0 is put straight back), so this keeps what
 * is typed as text, tells the parent only when the text is a valid number, and restores the last valid
 * number when the box is left empty or invalid.
 */
export function NumberField({
  value,
  onValue,
  ...rest
}: {
  value: number;
  onValue: (n: number) => void;
} & Omit<React.ComponentProps<typeof Input>, "value" | "onChange" | "type">) {
  const [text, setText] = useState(String(value));

  // Follow a change made from outside (a reset, new defaults), but not while the typed text already means that number.
  useEffect(() => {
    setText((current) =>
      current.trim() !== "" && Number(current) === value ? current : String(value),
    );
  }, [value]);

  return (
    <Input
      {...rest}
      type="number"
      value={text}
      onChange={(e) => {
        setText(e.target.value);
        const n = Number(e.target.value);
        if (e.target.value.trim() !== "" && Number.isFinite(n)) onValue(n);
      }}
      onBlur={(e) => {
        if (e.target.value.trim() === "" || !Number.isFinite(Number(e.target.value)))
          setText(String(value));
        rest.onBlur?.(e);
      }}
    />
  );
}
