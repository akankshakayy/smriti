/** E-mail addresses and phone numbers are always links (14.18): mailto: / tel:. */
export function EmailLink({ email }: { email: string }) {
  return (
    <a className="contact-link" href={`mailto:${email}`}>
      {email}
    </a>
  );
}

export function PhoneLink({ phone }: { phone: string }) {
  return (
    <a className="contact-link" href={`tel:${phone.replace(/[^\d+]/g, "")}`}>
      {phone}
    </a>
  );
}
