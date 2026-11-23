/*
 * Copyright (c) 2026 Huawei Technologies Co., Ltd.
 * mcp-opengauss is licensed under Mulan PSL v2.
 * You can use this software according to the terms and conditions of the Mulan PSL v2.
 * You may obtain a copy of Mulan PSL v2 at:
 *          http://license.coscl.org.cn/MulanPSL2
 * THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND,
 * EITHER EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT,
 * MERCHANTABILITY OR FIT FOR A PARTICULAR PURPOSE.
 * See the Mulan PSL v2 for more details.
 */

package org.opengauss.migrationmcp.utils;

import io.restassured.RestAssured;
import io.restassured.config.SSLConfig;

public class RestAssuredUtils {
    /**
     * 设置rest请求的服务地址
     *
     * @param baseUri 服务地址
     */
    public static void setBaseUri(String baseUri) {
        RestAssured.baseURI = baseUri;
        RestAssured.config = RestAssured.config().sslConfig(new SSLConfig().relaxedHTTPSValidation());
    }

    /**
     * 设置rest请求的根路径
     *
     * @param basePath 根路径
     */
    public static void setBasePath(String basePath) {
        RestAssured.basePath = basePath;
    }
}
