#include "bm25_index.h"
#include <sstream>
extern "C" int rigel_bm25(const char **documents, int n, const char *query, double *out) {
    try {
        std::vector<std::string> docs;
        for (int i = 0; i < n; ++i) docs.emplace_back(documents[i]);
        BM25Index index(1.5, .75); index.build(docs);
        std::istringstream input(query); std::vector<std::string> terms; std::string term;
        while (input >> term) terms.push_back(term);
        auto scores = index.get_scores(terms);
        for (int i = 0; i < n; ++i) out[i] = scores[i];
        return 0;
    } catch (...) { return -1; }
}
