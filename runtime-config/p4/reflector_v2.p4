/* p4-virt: reflector_v2 (+v2_tbl) -- link test, swaps MACs and hairpins out the ingress port */
/* -*- P4_16 -*- */
/* USER: alpha  -- standalone TNA program.
 * Role: pure L2 forwarder, keyed on ethernet.ether_type (ethernet only).
 * NOTE: deliberately uses GENERIC top-level names (ethernet_h, ig_headers_t,
 * Ingress, l2_fwd, IngressParser, ...) that COLLIDE with the other users'
 * programs -- this is what the consolidator must disambiguate by namespace.
 */
#include <core.p4>
#include <tna.p4>

header ethernet_h { bit<48> dst_addr; bit<48> src_addr; bit<16> ether_type; }
struct ig_headers_t  { ethernet_h ethernet; }
struct ig_metadata_t { bit<16> class_id; }
struct eg_headers_t  { }
struct eg_metadata_t { }

parser IngressParser(packet_in pkt, out ig_headers_t hdr, out ig_metadata_t meta,
        out ingress_intrinsic_metadata_t ig_intr_md) {
    state start {
        pkt.extract(ig_intr_md);
        pkt.advance(PORT_METADATA_SIZE);
        transition parse_ethernet;
    }
    state parse_ethernet { pkt.extract(hdr.ethernet); transition accept; }
}
control Ingress(inout ig_headers_t hdr, inout ig_metadata_t meta,
        in ingress_intrinsic_metadata_t ig_intr_md,
        in ingress_intrinsic_metadata_from_parser_t ig_prsr_md,
        inout ingress_intrinsic_metadata_for_deparser_t ig_dprsr_md,
        inout ingress_intrinsic_metadata_for_tm_t ig_tm_md) {
    /* reflector: return every frame to its sender (swap MACs, same port) */
    action set_src(bit<48> m) { hdr.ethernet.src_addr = m; }
    table v2_tbl {
        key = { hdr.ethernet.ether_type : exact; }
        actions = { set_src; NoAction; }
        default_action = NoAction();
        size = 64;
    }
    apply {
        v2_tbl.apply();
        bit<48> tmp = hdr.ethernet.dst_addr;
        hdr.ethernet.dst_addr = hdr.ethernet.src_addr;
        hdr.ethernet.src_addr = tmp;
        ig_tm_md.ucast_egress_port = ig_intr_md.ingress_port;
    }
}
control IngressDeparser(packet_out pkt, inout ig_headers_t hdr, in ig_metadata_t meta,
        in ingress_intrinsic_metadata_for_deparser_t ig_dprsr_md) {
    apply { pkt.emit(hdr); }
}
parser EgressParser(packet_in pkt, out eg_headers_t hdr, out eg_metadata_t meta,
        out egress_intrinsic_metadata_t eg_intr_md) {
    state start { pkt.extract(eg_intr_md); transition accept; }
}
control Egress(inout eg_headers_t hdr, inout eg_metadata_t meta,
        in egress_intrinsic_metadata_t eg_intr_md,
        in egress_intrinsic_metadata_from_parser_t eg_prsr_md,
        inout egress_intrinsic_metadata_for_deparser_t eg_dprsr_md,
        inout egress_intrinsic_metadata_for_output_port_t eg_oport_md) {
    apply { }
}
control EgressDeparser(packet_out pkt, inout eg_headers_t hdr, in eg_metadata_t meta,
        in egress_intrinsic_metadata_for_deparser_t eg_dprsr_md) {
    apply { pkt.emit(hdr); }
}

Pipeline(IngressParser(), Ingress(), IngressDeparser(),
         EgressParser(),  Egress(),  EgressDeparser()) pipe;
Switch(pipe) main;
