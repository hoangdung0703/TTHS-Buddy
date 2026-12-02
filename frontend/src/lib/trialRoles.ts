// The six roles of the mock trial, shared by /trial/new (role picker) and the landing page (role
// cards). Pure module (no "@/" imports) so `node --test` can load it.

export interface RoleCard {
  key: string;
  label: string;
  description: string;
  basis?: { dieu: string; label: string }[];
}

// The six roles of the design (THIET-KE Mục 7, màn 2A). Only the ones listed in config.user_roles
// are selectable; the rest are shown dimmed as "Sắp có". A role the server enables but this list
// does not know is not offered: the hearing screen would not know how to present it.
export const ROLE_CARDS: RoleCard[] = [
  {
    key: "ksv",
    label: "Kiểm sát viên",
    description: "Công bố cáo trạng, xét hỏi, luận tội và đối đáp để bảo vệ quan điểm truy tố.",
    basis: [{ dieu: "42", label: "Điều 42 BLTTHS" }]
  },
  {
    key: "luat_su",
    label: "Luật sư bào chữa",
    description: "Xét hỏi, trình bày bài bào chữa và đối đáp để bảo vệ quyền lợi của bị cáo.",
    basis: [{ dieu: "73", label: "Điều 73 BLTTHS" }]
  },
  {
    key: "bi_cao",
    label: "Bị cáo",
    description: "Trả lời xét hỏi, tự bào chữa và nói lời sau cùng.",
    basis: [{ dieu: "61", label: "Điều 61 BLTTHS" }]
  },
  // Contract 3.1: pill "Điều 45 BLTTHS".
  {
    key: "chu_toa",
    label: "Chủ tọa phiên tòa",
    description: "Điều hành phiên tòa, tự quyết định hình phạt và tuyên án.",
    basis: [{ dieu: "45", label: "Điều 45 BLTTHS" }]
  },
  // Contract 3.1: "Điều 47, 258 BLTTHS", one pill per article so each opens its own text.
  {
    key: "thu_ky",
    label: "Thư ký phiên tòa",
    description: "Báo cáo sự có mặt, ghi chép và tự viết biên bản phiên tòa.",
    basis: [
      { dieu: "47", label: "Điều 47" },
      { dieu: "258", label: "Điều 258 BLTTHS" }
    ]
  },
  // Contract 3.1: no article pill on this card.
  { key: "nguoi_xem", label: "Người xem", description: "Theo dõi trọn một phiên tòa do hệ thống đóng mọi vai." }
];

// The role a link asked for with ?role=<key> (landing page role cards), if it is one of the cards.
// Whether the server has it enabled is checked by the page against config.user_roles.
export function roleFromQuery(search: string): string | null {
  const value = new URLSearchParams(search).get("role");
  return value !== null && ROLE_CARDS.some((card) => card.key === value) ? value : null;
}
