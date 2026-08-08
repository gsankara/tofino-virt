/* -*- P4_16 -*- */
/* USER: gamma  -- standalone TNA program.
 * Role: default-DROP IPv4 ACL. Only source addresses explicitly installed in
 * the `acl` table are allowed (action allow -> forward); everything else drops.
 * Distinct table name (`acl`), distinct key (ipv4.src_addr), distinct metadata.
 * Reuses the same generic identifiers on purpose (collision test).
 */
#include <core.p4>
#include <tna.p4>

const bit<16> ETHERTYPE_IPV4 = 0x0800;

header ethernet_h { bit<48> dst_addr; bit<48> src_addr; bit<16> ether_type; }
header ipv4_h {
    bit<4> version; bit<4> ihl; bit<8> diffserv; bit<16> total_len;
    bit<16> identification; bit<3> flags; bit<13> frag_offset;
    bit<8> ttl; bit<8> protocol; bit<16> hdr_checksum;
    bit<32> src_addr; bit<32> dst_addr;
}
struct ig_headers_t  { ethernet_h ethernet; ipv4_h ipv4; }
struct ig_metadata_t { bit<8> permit; }
struct eg_headers_t  { }
struct eg_metadata_t { }

parser IngressParser(packet_in pkt, out ig_headers_t hdr, out ig_metadata_t meta,
        out ingress_intrinsic_metadata_t ig_intr_md) {
    state start {
        pkt.extract(ig_intr_md);
        pkt.advance(PORT_METADATA_SIZE);
        transition parse_ethernet;
    }
    state parse_ethernet {
        pkt.extract(hdr.ethernet);
        transition select(hdr.ethernet.ether_type) {
            ETHERTYPE_IPV4: parse_ipv4;
            default: accept;
        }
    }
    state parse_ipv4 { pkt.extract(hdr.ipv4); transition accept; }
}
control Ingress(inout ig_headers_t hdr, inout ig_metadata_t meta,
        in ingress_intrinsic_metadata_t ig_intr_md,
        in ingress_intrinsic_metadata_from_parser_t ig_prsr_md,
        inout ingress_intrinsic_metadata_for_deparser_t ig_dprsr_md,
        inout ingress_intrinsic_metadata_for_tm_t ig_tm_md) {
    action allow(PortId_t port) { ig_tm_md.ucast_egress_port = port; }
    action deny() { ig_dprsr_md.drop_ctl = 1; }
    table acl {
        key = { hdr.ipv4.src_addr : exact; }
        actions = { allow; deny; }
        default_action = deny();   /* default DROP */
        size = 1024;
    }
    apply {
        if (hdr.ipv4.isValid()) { acl.apply(); }
        else { ig_dprsr_md.drop_ctl = 1; }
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
